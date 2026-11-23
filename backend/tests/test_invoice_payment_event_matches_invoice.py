"""FF-33-R005 (#1614): the two invoice rails beside trainer packages.

A paid Checkout Session marks an invoice paid only when it is that invoice's
own Session, for the amount charged, in its currency.

- Barn invoices already checked this for an invoice with a saved
  `financial_command`. An invoice without one (the legacy shape: its checkout
  was made before 14 Oct 2026, when commands arrived) skipped the amount, the
  currency and the paid status. Now it checks them too. A legacy invoice with
  no stored amount (a checkout made before 29 Sep 2026) cannot be checked, so
  it is refused for an operator.
- Provider invoices already bound the Session, the amount and the currency
  (`_provider_session_matches`); nothing named those checks in a test. These do.

A refused event changes nothing and is a failed row in that rail's event
ledger, with the reason. A repeat of the invoice's own payment is ok and
changes nothing.

Each invoice's checkout is made by the real checkout route, so the saved
Session and amount are the ones the app wrote. The fakes are those of
test_barn_invoice_payments.py and test_provider_payments.py.
"""
from __future__ import annotations

import itertools
import sys
from pathlib import Path
from typing import Any, Dict, List

import pytest

_HERE = Path(__file__).resolve().parent
for _p in (_HERE, _HERE.parent):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import test_barn_invoice_payments as barn  # noqa: E402
import test_provider_payments as prov  # noqa: E402

_event_ids = itertools.count(1)
_ABSENT = object()


def _session_event(row, metadata_key, event_type="checkout.session.completed", **over) -> Dict[str, Any]:
    """What Stripe sends for the invoice's own paid Session, unless overridden."""
    obj = {"id": row["stripe_checkout_session_id"], "object": "checkout.session", "metadata": {metadata_key: row["id"]},
           "payment_intent": "pi_own", "payment_status": "paid", "amount_total": row["amount_charged_cents"],
           "currency": "usd"}
    obj.update(over)
    for key in [k for k, v in obj.items() if v is _ABSENT]:
        del obj[key]
    return {"id": f"evt_inv_{next(_event_ids)}", "type": event_type, "data": {"object": obj}}


# ---------------------------------------------------------------------------
# Barn invoices
# ---------------------------------------------------------------------------

BARN_WEBHOOK = "/api/webhook/stripe-barn-invoices"


def _barn_invoice(monkeypatch, *, legacy: bool):
    monkeypatch.delenv("STRIPE_BARN_INVOICE_WEBHOOK_SECRET", raising=False)
    barn._patch_stripe(monkeypatch)
    db = barn._FakeDB()
    db.barns.rows.append(barn._onboarded_barn())
    db.invoices.rows.append(barn._invoice(total=100.0))
    client, _ = barn._billing_client(barn._owner(), db)
    r = client.post("/api/invoices/inv-1/checkout")
    assert r.status_code == 200, r.text
    row = db.invoices.rows[0]
    assert row["status"] == "open" and row["stripe_checkout_session_id"] and row["amount_charged_cents"] > 10000
    assert row["financial_command"]["kind"] == "checkout"
    if legacy:
        # The legacy shape, named in this file's docstring: the same invoice as its checkout left it
        # before commands existed. Nothing else is changed.
        del row["financial_command"]
        row.pop("financial_revision", None)
    return db, row


def _barn_post(db, event):
    r = barn._webhook_client(db).post(BARN_WEBHOOK, json=event)
    assert r.status_code == 200, r.text
    return next(e for e in db.barn_invoice_billing_events.rows if e["id"] == event["id"])


def _barn_event(row, event_type="checkout.session.completed", **over):
    return _session_event(row, "equinesync_invoice_id", event_type, **over)


def _unpaid(row):
    return row["status"] == "open" and "paid_at" not in row and "paid_via" not in row \
        and "stripe_payment_intent_id" not in row


@pytest.mark.parametrize("legacy", [True, False], ids=["legacy", "with-command"])
def test_a_barn_invoices_own_paid_session_marks_it_paid(monkeypatch, legacy):
    db, row = _barn_invoice(monkeypatch, legacy=legacy)
    ledger_row = _barn_post(db, _barn_event(row))
    assert row["status"] == "paid" and row["paid_via"] == "stripe_connect" and row["stripe_payment_intent_id"] == "pi_own"
    assert ledger_row["processing_status"] == "ok" and ledger_row["summary"] == "invoice_paid inv-1"


@pytest.mark.parametrize("legacy", [True, False], ids=["legacy", "with-command"])
@pytest.mark.parametrize("event_type", ["checkout.session.completed", "checkout.session.async_payment_succeeded"])
@pytest.mark.parametrize("amount", ["one-cent-less", "one-cent-more", "absent", "as-text", "as-float", "true"])
def test_a_paid_session_for_another_amount_leaves_a_barn_invoice_unpaid(monkeypatch, legacy, event_type, amount):
    db, row = _barn_invoice(monkeypatch, legacy=legacy)
    charged = row["amount_charged_cents"]
    sent = {"one-cent-less": charged - 1, "one-cent-more": charged + 1, "absent": _ABSENT, "as-text": str(charged),
            "as-float": float(charged), "true": True}[amount]
    ledger_row = _barn_post(db, _barn_event(row, event_type, amount_total=sent))
    assert _unpaid(row), row
    assert ledger_row["processing_status"] == "failed"
    assert ledger_row["summary"] == "invoice_payment_evidence_mismatch inv-1"


@pytest.mark.parametrize("legacy", [True, False], ids=["legacy", "with-command"])
@pytest.mark.parametrize("currency", ["eur", "", _ABSENT], ids=["eur", "empty", "absent"])
def test_a_paid_session_in_another_currency_leaves_a_barn_invoice_unpaid(monkeypatch, legacy, currency):
    db, row = _barn_invoice(monkeypatch, legacy=legacy)
    ledger_row = _barn_post(db, _barn_event(row, currency=currency))
    assert _unpaid(row), row
    assert ledger_row["processing_status"] == "failed"
    assert ledger_row["summary"] == "invoice_payment_evidence_mismatch inv-1"


@pytest.mark.parametrize("legacy", [True, False], ids=["legacy", "with-command"])
@pytest.mark.parametrize("payment_status", [_ABSENT, "requires_payment_method"], ids=["absent", "other"])
def test_a_session_that_does_not_say_it_is_paid_leaves_a_barn_invoice_unpaid(monkeypatch, legacy, payment_status):
    db, row = _barn_invoice(monkeypatch, legacy=legacy)
    ledger_row = _barn_post(db, _barn_event(row, payment_status=payment_status))
    assert _unpaid(row), row
    assert ledger_row["processing_status"] == "failed"
    assert ledger_row["summary"] == "invoice_payment_evidence_mismatch inv-1"


@pytest.mark.parametrize("legacy", [True, False], ids=["legacy", "with-command"])
def test_another_paid_session_leaves_a_barn_invoice_unpaid(monkeypatch, legacy):
    db, row = _barn_invoice(monkeypatch, legacy=legacy)
    ledger_row = _barn_post(db, _barn_event(row, id="cs_test_someone_elses"))
    assert _unpaid(row), row
    assert ledger_row["processing_status"] == "failed"
    assert ledger_row["summary"] == "invoice_command_requires_reconciliation inv-1"


@pytest.mark.parametrize("with_amount", [True, False], ids=["event-with-amount", "event-without-amount"])
def test_a_legacy_barn_invoice_with_no_stored_amount_is_refused_for_an_operator(monkeypatch, with_amount):
    """A checkout made before 29 Sep 2026 stored no amount charged: there is nothing to compare, so the
    event is refused rather than believed. The stored amount is removed here to make that older shape."""
    db, row = _barn_invoice(monkeypatch, legacy=True)
    charged = row.pop("amount_charged_cents")
    event = _session_event({**row, "amount_charged_cents": charged}, "equinesync_invoice_id",
                           amount_total=charged if with_amount else _ABSENT)
    ledger_row = _barn_post(db, event)
    assert _unpaid(row), row
    assert ledger_row["processing_status"] == "failed"
    assert ledger_row["summary"] == "invoice_payment_evidence_mismatch inv-1"


@pytest.mark.parametrize("stored", ["absent", "present"])
def test_a_refused_barn_payment_is_logged_under_one_code_with_the_invoice_and_the_payment(monkeypatch, caplog, stored):
    """The lead's condition on #1614 (23 Nov 2026): a payment event that does not match what the invoice
    was charged is money received and not applied, so it must not be silent. The error line starts with
    one fixed code and names the invoice, the Checkout Session and the payment intent, and says whether
    the invoice had a stored amount (the legacy shape has none), so the payment can be found in Stripe
    and recorded on the invoice by hand."""
    import logging

    db, row = _barn_invoice(monkeypatch, legacy=True)
    charged = row["amount_charged_cents"]
    if stored == "absent":
        row.pop("amount_charged_cents")
        event = _session_event({**row, "amount_charged_cents": charged}, "equinesync_invoice_id")
    else:
        event = _barn_event(row, amount_total=charged + 1)
    with caplog.at_level(logging.WARNING, logger="equinesync.barn_invoice_payments"):
        ledger_row = _barn_post(db, event)
    assert _unpaid(row), row
    assert ledger_row["processing_status"] == "failed"
    coded = [record for record in caplog.records if record.name == "equinesync.barn_invoice_payments"
             and "barn_invoice_payment_evidence_mismatch" in record.getMessage()]
    assert [record.levelname for record in coded] == ["ERROR"]
    said = coded[0].getMessage()
    paid = event["data"]["object"]
    assert said.startswith("barn_invoice_payment_evidence_mismatch: ")
    assert "invoice=inv-1" in said
    assert f"checkout_session={paid['id']}" in said and f"payment_intent={paid['payment_intent']}" in said
    assert f"stored_amount={stored}" in said


@pytest.mark.parametrize("legacy", [True, False], ids=["legacy", "with-command"])
def test_a_barn_payment_that_matches_logs_no_mismatch(monkeypatch, caplog, legacy):
    """The code is for a refused payment only: the invoice's own paid Session says nothing under it."""
    import logging

    db, row = _barn_invoice(monkeypatch, legacy=legacy)
    with caplog.at_level(logging.WARNING, logger="equinesync.barn_invoice_payments"):
        _barn_post(db, _barn_event(row))
    assert row["status"] == "paid"
    assert not [record for record in caplog.records if "barn_invoice_payment_evidence_mismatch" in record.getMessage()]


@pytest.mark.parametrize("legacy", [True, False], ids=["legacy", "with-command"])
def test_a_second_event_for_a_paid_barn_invoice_changes_nothing(monkeypatch, legacy):
    db, row = _barn_invoice(monkeypatch, legacy=legacy)
    _barn_post(db, _barn_event(row))
    paid_at = row["paid_at"]
    again = _barn_post(db, _barn_event(row, "checkout.session.async_payment_succeeded"))
    other = _barn_post(db, _barn_event(row, id="cs_test_someone_elses", payment_intent="pi_other"))
    assert again["processing_status"] == "ok" and again["summary"] == "invoice_already_paid inv-1"
    assert other["processing_status"] == "failed"
    assert row["status"] == "paid" and row["paid_at"] == paid_at and row["stripe_payment_intent_id"] == "pi_own"


# ---------------------------------------------------------------------------
# Provider invoices
# ---------------------------------------------------------------------------

PROVIDER_WEBHOOK = "/api/webhook/stripe-provider-payments"


def _provider_invoice(monkeypatch):
    monkeypatch.delenv("STRIPE_PROVIDER_WEBHOOK_SECRET", raising=False)
    monkeypatch.setenv("STRIPE_API_KEY", "sk_test_provider_proof")
    calls: List[Dict[str, Any]] = []
    monkeypatch.setattr("routes.service_provider_payments.stripe_client",
                        lambda api_key=None: prov._FakeStripeClient(calls))
    db = prov._FakeDB()
    db.users.rows.append(prov._provider(stripe_connect_account_id="acct_1", stripe_connect_status="active"))
    db.provider_invoices.rows.append({
        "id": "pinv-1", "barn_id": "barn-1", "owner_id": "owner-1", "provider_user_id": "vet-1",
        "provider_name": "Dr. Vet", "horse_name": "Bella", "total": 100.0, "status": "open",
    })
    client, _ = prov._client(prov._owner(), db)
    r = client.post("/api/provider-invoices/pinv-1/checkout")
    assert r.status_code == 200, r.text
    row = db.provider_invoices.rows[0]
    assert row["status"] == "open" and row["stripe_checkout_session_id"] and row["amount_charged_cents"] == 10600
    return db, row


def _provider_post(db, event):
    r = prov._webhook_client(db).post(PROVIDER_WEBHOOK, json=event)
    assert r.status_code == 200, r.text
    return next(e for e in db.provider_billing_events.rows if e["id"] == event["id"])


def _provider_event(row, event_type="checkout.session.completed", **over):
    return _session_event(row, "provider_invoice_id", event_type, **over)


def test_a_provider_invoices_own_paid_session_marks_it_paid(monkeypatch):
    db, row = _provider_invoice(monkeypatch)
    ledger_row = _provider_post(db, _provider_event(row))
    assert row["status"] == "paid" and row["stripe_payment_intent_id"] == "pi_own"
    assert ledger_row["processing_status"] == "ok" and ledger_row["summary"] == "invoice_paid pinv-1"


@pytest.mark.parametrize("event_type", ["checkout.session.completed", "checkout.session.async_payment_succeeded"])
@pytest.mark.parametrize("over", [
    {"id": "cs_test_someone_elses"}, {"id": _ABSENT},
    {"amount_total": 10599}, {"amount_total": 10601}, {"amount_total": _ABSENT}, {"amount_total": "10600"},
    {"amount_total": 10600.0}, {"amount_total": True},
    {"currency": "eur"}, {"currency": _ABSENT},
], ids=["another-session", "no-session-id", "one-cent-less", "one-cent-more", "no-amount", "amount-as-text",
        "amount-as-float", "amount-true", "eur", "no-currency"])
def test_a_paid_session_that_is_not_the_provider_invoices_own_leaves_it_unpaid(monkeypatch, event_type, over):
    db, row = _provider_invoice(monkeypatch)
    ledger_row = _provider_post(db, _provider_event(row, event_type, **over))
    assert row["status"] == "open" and "paid_at" not in row and "stripe_payment_intent_id" not in row, row
    assert ledger_row["processing_status"] == "failed"
    assert ledger_row["summary"] == "invoice_session_requires_reconciliation pinv-1"


def test_a_second_event_for_a_paid_provider_invoice_changes_nothing(monkeypatch):
    db, row = _provider_invoice(monkeypatch)
    _provider_post(db, _provider_event(row))
    paid_at = row["paid_at"]
    again = _provider_post(db, _provider_event(row, "checkout.session.async_payment_succeeded"))
    other_intent = _provider_post(db, _provider_event(row, payment_intent="pi_other"))
    other_session = _provider_post(db, _provider_event(row, id="cs_test_someone_elses"))
    assert again["processing_status"] == "ok" and again["summary"] == "invoice_paid pinv-1"
    assert other_intent["processing_status"] == "failed"
    assert other_intent["summary"] == "invoice_state_requires_reconciliation pinv-1"
    assert other_session["processing_status"] == "failed"
    assert row["status"] == "paid" and row["paid_at"] == paid_at and row["stripe_payment_intent_id"] == "pi_own"

"""FF-33-R004 PR 1 (item 16 on #1670): a provider invoice whose payee account changed since it was issued is refused at
checkout until it is reissued, as trainer agreements already are.

Q10 on #1670 (7093829558, "yes, as you recommend"): "refused until the invoice is reissued, as trainer agreements
already are". The reading this is built on is posted on #1670 (8034792626):
- The account stored on the invoice at issue (``payee_connect_account_id``: the practitioner's own, or the practice's)
  is compared with the payee's current one at checkout. Different: 409, nothing is held and Stripe is not called.
- As the trainer-agreement rule (core/trainer_invoice_payments.py), only when an account was stored at issue.
- Provider invoices have no reissue step: the provider voids the invoice and issues a new one, which stores the current
  account, and that one is paid.
- Behind FINANCE_FEATURES=payee_continuity. Off, checkout pays the current account and records it, as before.

The KYC-3 harness (test_provider_practice_payee): the fake database, the fake Stripe and the real routes.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1]
for path in (BACKEND, BACKEND / "tests"):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from test_provider_kyc_eligibility import OWNER, VET, _account, _client  # noqa: E402
from test_provider_practices import _apply, _on, _practice_account  # noqa: E402
from test_provider_practice_payee import (  # noqa: E402
    _DB, _eligible_practice, _horse, _invoice, _practice, _seed_vet_account, _stripe,
)
from routes.service_provider_payments import build_router as build_provider_router  # noqa: E402

SWITCH = "payee_continuity"
REFUSAL = ("The payout account for this invoice changed after it was issued. The provider needs to reissue the "
           "invoice before it can be paid.")


@pytest.fixture(autouse=True)
def _quiet_audit(monkeypatch):
    async def record(**kwargs):
        return None
    monkeypatch.setattr("core.audit.record", record)


@pytest.fixture
def on(monkeypatch):
    _on(monkeypatch)                                    # practices, so a practice can be the payee
    monkeypatch.setenv("FINANCE_FEATURES", SWITCH)


def _row(db, invoice_id):
    return next(row for row in db.provider_invoices.rows if row["id"] == invoice_id)


def _vet_account_becomes(db, account_id):
    """The practitioner's payout account is replaced at Stripe (a new Express account, or one an operator re-linked)."""
    user = next(row for row in db.users.rows if row["id"] == VET["id"])
    user["stripe_connect_account_id"] = account_id
    _apply(db, _account(id=account_id, metadata={"equinesync_user_id": VET["id"]}))


def _checkout(db, invoice_id):
    return _client(build_provider_router, OWNER, db).post(f"/api/provider-invoices/{invoice_id}/checkout")


def _issued(db, **body):
    answer = _invoice(db, VET, **body)
    assert answer.status_code == 200, answer.text
    return answer.json()["id"]


def test_an_invoice_whose_providers_account_changed_since_issue_is_refused_at_checkout(monkeypatch, on):
    calls = _stripe(monkeypatch)
    db = _DB()
    _seed_vet_account(db)
    _horse(db)
    invoice_id = _issued(db, payee={"kind": "individual"})
    assert _row(db, invoice_id)["payee_connect_account_id"] == "acct_1"

    _vet_account_becomes(db, "acct_2")
    answer = _checkout(db, invoice_id)
    assert (answer.status_code, answer.json()["detail"]) == (409, REFUSAL)
    assert calls == []                                                  # Stripe is never asked
    row = _row(db, invoice_id)
    assert row["payee_connect_account_id"] == "acct_1"                  # the account it was issued with is kept
    assert not row.get("financial_effect") and not row.get("stripe_checkout_session_id")   # nothing is held


def test_a_practice_whose_account_changed_since_issue_is_refused_the_same_way(monkeypatch, on):
    calls = _stripe(monkeypatch)
    db = _DB()
    _seed_vet_account(db)
    _horse(db)
    pid = _eligible_practice(db, monkeypatch)
    invoice_id = _issued(db)                                            # billed through the practice
    assert _row(db, invoice_id)["payee_connect_account_id"] == "acct_prac"

    _practice(db, pid)["stripe_connect_account_id"] = "acct_prac_2"
    _apply(db, _practice_account(pid, id="acct_prac_2"))
    answer = _checkout(db, invoice_id)
    assert (answer.status_code, answer.json()["detail"]) == (409, REFUSAL)
    assert calls == [] and _row(db, invoice_id)["payee_connect_account_id"] == "acct_prac"


def test_an_unchanged_account_is_paid_as_before(monkeypatch, on):
    calls = _stripe(monkeypatch)
    db = _DB()
    _seed_vet_account(db)
    _horse(db)
    invoice_id = _issued(db, payee={"kind": "individual"})
    answer = _checkout(db, invoice_id)
    assert answer.status_code == 200, answer.text
    assert calls[-1]["params"]["payment_intent_data"]["transfer_data"]["destination"] == "acct_1"


def test_an_invoice_stored_without_an_account_is_paid_to_the_current_one(monkeypatch, on):
    """As the trainer-agreement rule: only an account stored at issue is compared (an invoice from before KYC-3)."""
    calls = _stripe(monkeypatch)
    db = _DB()
    _seed_vet_account(db)
    _horse(db)
    invoice_id = _issued(db, payee={"kind": "individual"})
    _row(db, invoice_id)["payee_connect_account_id"] = None
    _vet_account_becomes(db, "acct_2")
    answer = _checkout(db, invoice_id)
    assert answer.status_code == 200, answer.text
    assert calls[-1]["params"]["payment_intent_data"]["transfer_data"]["destination"] == "acct_2"


def test_the_payees_own_block_comes_first(monkeypatch, on):
    """An account that can't take payments says so, whatever changed: the provider has that to fix first."""
    calls = _stripe(monkeypatch)
    db = _DB()
    _seed_vet_account(db)
    _horse(db)
    invoice_id = _issued(db, payee={"kind": "individual"})
    user = next(row for row in db.users.rows if row["id"] == VET["id"])
    user["stripe_connect_account_id"], user["stripe_connect_status"] = "acct_2", "pending"
    answer = _checkout(db, invoice_id)
    assert (answer.status_code, answer.json()["detail"]) == (409, "This provider has not completed payment onboarding yet.")
    assert calls == []


def test_a_reissued_invoice_is_paid_to_the_new_account(monkeypatch, on):
    calls = _stripe(monkeypatch)
    db = _DB()
    _seed_vet_account(db)
    _horse(db)
    old = _issued(db, payee={"kind": "individual"})
    _vet_account_becomes(db, "acct_2")
    assert _checkout(db, old).status_code == 409

    provider = _client(build_provider_router, VET, db)
    voided = provider.post(f"/api/service-provider/invoices/{old}/void", json={"reason": "Payout account changed"})
    assert voided.status_code == 200, voided.text
    new = _issued(db, payee={"kind": "individual"})
    assert _row(db, new)["payee_connect_account_id"] == "acct_2"
    answer = _checkout(db, new)
    assert answer.status_code == 200, answer.text
    assert calls[-1]["params"]["payment_intent_data"]["transfer_data"]["destination"] == "acct_2"


def test_switched_off_checkout_pays_the_current_account_as_before(monkeypatch, on):
    monkeypatch.setenv("FINANCE_FEATURES", "barn_credit")
    calls = _stripe(monkeypatch)
    db = _DB()
    _seed_vet_account(db)
    _horse(db)
    invoice_id = _issued(db, payee={"kind": "individual"})
    _vet_account_becomes(db, "acct_2")
    answer = _checkout(db, invoice_id)
    assert answer.status_code == 200, answer.text
    assert calls[-1]["params"]["payment_intent_data"]["transfer_data"]["destination"] == "acct_2"
    assert _row(db, invoice_id)["payee_connect_account_id"] == "acct_2"          # recorded over, as before

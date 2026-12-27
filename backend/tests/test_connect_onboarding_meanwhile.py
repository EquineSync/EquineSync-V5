"""A payout-onboarding request whose row is deleted, or made by someone else, while it runs.

``test_connect_onboarding_one_account.py`` covers both through the routes. These two look at the answer itself, so a
missing refusal or an escaping database error fails the check instead of stopping the test before it.
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from pymongo.errors import DuplicateKeyError

BACKEND = Path(__file__).resolve().parents[1]
for path in (BACKEND, BACKEND / "tests"):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

import test_barn_invoice_payments as B  # noqa: E402
import test_provider_kyc_eligibility as K  # noqa: E402
from core import provider_kyc as kyc  # noqa: E402
from test_connect_onboarding_one_account import stripe  # noqa: E402,F401


def test_saving_an_account_on_a_row_that_is_gone_is_refused():
    db = K._DB()
    with pytest.raises(HTTPException) as refused:
        asyncio.run(kyc.save_new_account(db.users, "gone", "acct_1",
                                         {"payout_eligibility": kyc.initial_eligibility(K.NOW)}))
    assert (refused.value.status_code, refused.value.detail) == (
        409, "Payout onboarding could not be started. Try again.")
    assert db.users.rows == []


def test_a_barn_row_made_meanwhile_is_not_a_server_error(monkeypatch, stripe):  # noqa: F811
    K._capture_audit(monkeypatch)
    db = K._DB()
    update = db.barns.update_one

    async def update_one(query, change, upsert=False):
        if upsert:  # what MongoDB answers when the other request's row has just taken the fixed _id
            db.barns.rows.append({"id": "barn-1", "stripe_connect_account_id": "acct_other"})
            raise DuplicateKeyError("E11000 duplicate key")
        return await update(query, change)
    monkeypatch.setattr(db.barns, "update_one", update_one)
    app = B._billing_client(B._admin(), db)[0].app
    # an error that escapes the route is answered as 500 here, not raised into the test
    answer = TestClient(app, raise_server_exceptions=False).post("/api/billing/connect/onboarding-link")
    assert answer.status_code == 200, answer.text
    assert answer.json()["stripe_connect_account_id"] == "acct_other"
    assert stripe.links == [("acct_other", "account_onboarding")]

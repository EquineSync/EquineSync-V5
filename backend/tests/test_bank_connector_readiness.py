"""FF-40-R006: docs/BANK_CONNECTOR_READINESS.md says that no bank connector is built, that the integrations
inventory and its prepare step are internal preparation only, and that a verified bank alone settles nothing.
These tests keep each of those true, or the doc changes with them."""
from __future__ import annotations

import os
import re
import sys
from pathlib import Path
from typing import Any, Dict, List

from fastapi import FastAPI
from fastapi.testclient import TestClient

os.environ.setdefault("MONGO_URL", "mongodb://localhost:27017/test")
os.environ.setdefault("DB_NAME", "equinesync_test")

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from core import checkout_settle, platform_service_fee  # noqa: E402
from routes.backlog import build_router as build_backlog_router  # noqa: E402

DOC = (ROOT / "docs" / "BANK_CONNECTOR_READINESS.md").read_text()
BANK_WORDS = re.compile(r"plaid|financial[_ -]?connections|financialconnections|link_token|linkToken", re.I)
INVENTORY = ["stripe", "quickbooks", "google_calendar", "push_notifications", "wearables", "qr_horse_id",
             "document_scanning"]


class _Collection:
    def __init__(self):
        self.rows: List[Dict[str, Any]] = []

    async def insert_one(self, doc, **_kwargs):
        self.rows.append(dict(doc))


class _DB:
    """Records every collection the routes touch, so a test can say nothing else was written."""

    def __init__(self):
        self.collections: Dict[str, _Collection] = {}

    def __getitem__(self, name):
        return self.collections.setdefault(name, _Collection())

    __getattr__ = __getitem__


def _client():
    db = _DB()

    async def get_current_user():
        return {"id": "admin-1", "barn_id": "barn-1", "role": "admin", "full_name": "Synthetic Admin"}

    app = FastAPI()
    app.include_router(build_backlog_router(db=db, get_current_user=get_current_user, new_id=lambda: "row-1"),
                       prefix="/api")
    return TestClient(app), db


def _source_files():
    for base in (BACKEND, ROOT / "frontend" / "src"):
        for path in base.rglob("*"):
            if path.suffix not in {".py", ".js", ".jsx", ".ts", ".tsx"} or "node_modules" in path.parts:
                continue
            if "tests" in path.parts or ".test." in path.name:
                continue
            yield path


def test_no_bank_connector_code_exists_while_the_doc_says_none():
    hits = sorted(str(p.relative_to(ROOT)) for p in _source_files() if BANK_WORDS.search(p.read_text(errors="replace")))
    assert hits == [], f"update docs/BANK_CONNECTOR_READINESS.md for: {hits}"
    assert "| Bank connector code | None." in DOC


def test_the_integrations_inventory_names_no_bank_connector():
    client, _ = _client()
    response = client.get("/api/integrations/placeholders")
    assert response.status_code == 200
    providers = [row["provider"] for row in response.json()]
    assert providers == INVENTORY
    assert not [p for p in providers if BANK_WORDS.search(p) or "bank" in p]
    assert "lists stripe, quickbooks, google_calendar, push_notifications, wearables, qr_horse_id and document_scanning" in DOC
    screen = (ROOT / "frontend" / "src" / "pages" / "Integrations.jsx").read_text()
    listed = re.search(r"const PROVIDERS = \[([^\]]*)\]", screen).group(1)
    assert sorted(re.findall(r'"([a-z_]+)"', listed)) == sorted(INVENTORY)


def test_prepare_for_a_bank_provider_is_only_an_audited_request():
    client, db = _client()
    response = client.post("/api/integrations/plaid/prepare")
    assert response.status_code == 200
    body = response.json()
    assert body == {"provider": "plaid", "status": "configuration_ready",
                    "message": "Credentials and webhook configuration are required before live sync is enabled."}
    # One audit row, and nothing else written: no connection, no grant, no payment.
    assert sorted(name for name, c in db.collections.items() if c.rows) == ["backlog_audit_events"]
    [row] = db["backlog_audit_events"].rows
    assert row["action"] == "integration_prepare_requested" and row["metadata"] == {"provider": "plaid"}
    assert "answers `configuration_ready` for any provider name, a bank name included" in DOC


def test_the_only_bank_rail_is_checkout_with_instant_verification():
    assert platform_service_fee.STRIPE_PAYMENT_METHOD_TYPES[platform_service_fee.RAIL_BANK_TRANSFER] == ["us_bank_account"]
    assert platform_service_fee.BANK_TRANSFER_PAYMENT_METHOD_OPTIONS == {"us_bank_account": {"verification_method": "instant"}}
    assert "`us_bank_account` method with `verification_method: instant`" in DOC


def _session(**changes):
    session = {"id": "cs_synthetic", "payment_status": "paid", "payment_intent": "pi_synthetic",
               "amount_total": 10000, "currency": "usd"}
    session.update(changes)
    return session


def _intent(**changes):
    intent = {"id": "pi_synthetic", "status": "succeeded", "amount": 10000, "currency": "usd",
              "metadata": {"invoice_id": "inv-100"}, "transfer_data": {"destination": "acct_synthetic"},
              "latest_charge": {"object": "charge", "amount_refunded": 0, "disputed": False, "refunded": False}}
    intent.update(changes)
    return intent


def _differences(session, intent):
    return checkout_settle.differences(session, intent, session_id="cs_synthetic", invoice_id="inv-100",
                                       invoice_key="invoice_id", amount_cents=10000, currency="usd",
                                       destination="acct_synthetic")


def test_a_verified_bank_that_was_not_debited_settles_nothing():
    """The first walkthrough in code: the bank verified, the debit is still processing. The settle rule refuses."""
    processing = _differences(_session(payment_status="unpaid"), _intent(status="processing"))
    assert "session_not_paid" in processing and "payment_intent_not_succeeded" in processing
    # No PaymentIntent at all (nothing was ever debited) is refused too.
    assert "payment_intent_missing" in _differences(_session(payment_status="unpaid"), None)


def test_the_settle_rule_accepts_only_a_succeeded_payment_for_this_invoice():
    assert _differences(_session(), _intent()) == []
    assert "payment_intent_names_another_invoice" in _differences(_session(), _intent(metadata={"invoice_id": "inv-9"}))
    assert "amount" in _differences(_session(amount_total=9000), _intent(amount=9000))
    assert "A verified bank alone settles nothing" in DOC


def test_the_doc_marks_every_capability_unknown_unobserved_and_unverified():
    for capability in ("Plaid Auth", "Plaid Balance", "Plaid Identity", "Plaid Transactions", "Plaid Transfer",
                       "Stripe Financial Connections"):
        assert f"| **{capability}** |" in DOC, capability
    assert "EquineSync's contractual permission and its actual grants are **unknown**" in DOC
    assert "provider sandbox execution is **unobserved**" in DOC
    assert "production readiness is **unverified**" in DOC
    assert "**open, USD 100 due, no new payment or settlement entry, and no outbound money or sync call**" in DOC

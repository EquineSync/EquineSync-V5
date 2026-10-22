"""G1 (second slice) — provider-payment refund/void authority, per the same
two-tier shape FD-OPS-024 already established for subscription billing
(routes/admin_billing_actions.py) and barn invoicing (routes/billing.py),
applied here to routes/service_provider_payments.py's own real Stripe
Connect money movement (see test_provider_payments.py for the first slice:
onboarding, invoicing, checkout).

Provider tier (routes/service_provider_payments.py): the provider who
issued an invoice may void it unpaid, or refund it paid (full or partial),
against their own Connect destination charge.

Platform tier (routes/admin_billing_actions.py): the same platform billing
roles that already refund/void/credit subscriptions may override a refund
or void on ANY provider invoice, for dispute resolution.

Both real Stripe calls, both gated behind STRIPE_LIVE_PROVIDER_PAYMENTS_ENABLED
(the one flag this surface's checkout already uses) rather than a new flag.

No live Mongo, no live Stripe, no network — a fake DB + a fake Stripe
client, mirroring test_provider_payments.py's pattern.
"""
from __future__ import annotations

import pytest

import os
import sys
from pathlib import Path
from typing import Any, Dict, List

from fastapi import FastAPI
from fastapi.testclient import TestClient
from privileged_session_support import proven_verdict  # noqa: E402  (P01-D: the verdict the auth layer attaches)

os.environ.setdefault("MONGO_URL", "mongodb://localhost:27017/test")
os.environ.setdefault("DB_NAME", "equinesync_test")

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from core import provider_payments as pp  # noqa: E402
from routes.admin_billing_actions import build_router as build_admin_router  # noqa: E402
from routes.service_provider_payments import build_router as build_provider_router  # noqa: E402


# ---------------------------------------------------------------------------
# Fake DB primitives (mirrors tests/test_provider_payments.py)
# ---------------------------------------------------------------------------

def _value(doc: Dict[str, Any], key: str) -> Any:
    actual: Any = doc
    for part in key.split("."):
        if not isinstance(actual, dict):
            return None
        actual = actual.get(part)
    return actual


def _matches(doc: Dict[str, Any], query: Dict[str, Any]) -> bool:
    for key, expected in (query or {}).items():
        if key == "$or":
            if not any(_matches(doc, clause) for clause in expected):
                return False
            continue
        actual = _value(doc, key)
        if isinstance(expected, dict) and "$in" in expected:
            if actual not in expected["$in"]:
                return False
        elif isinstance(expected, dict) and "$exists" in expected:
            if (actual is not None) != expected["$exists"]:
                return False
        elif actual != expected:
            return False
    return True


def _project(doc: Dict[str, Any], projection: Dict[str, Any] | None) -> Dict[str, Any]:
    if not projection or projection == {"_id": 0}:
        return {k: v for k, v in doc.items() if k != "_id"}
    included = {k for k, v in projection.items() if v and k != "_id"}
    return {k: doc.get(k) for k in included if k in doc}


class _Cursor:
    def __init__(self, rows: List[Dict[str, Any]], projection=None):
        self.rows = rows
        self.projection = projection

    def sort(self, field, direction=1):
        if isinstance(field, list):
            field, direction = field[0]
        self.rows.sort(key=lambda row: str(_value(row, field) or ""), reverse=direction < 0)
        return self

    async def to_list(self, length=None, limit=None):
        max_rows = length if length is not None else limit
        selected = self.rows if max_rows is None else self.rows[:max_rows]
        return [_project(row, self.projection) for row in selected]


class _Collection:
    def __init__(self, rows=None):
        self.rows = list(rows or [])

    async def find_one(self, query, projection=None):
        for row in self.rows:
            if _matches(row, query or {}):
                return _project(row, projection)
        return None

    def find(self, query=None, projection=None):
        return _Cursor([row for row in self.rows if _matches(row, query or {})], projection)

    async def insert_one(self, doc):
        self.rows.append(dict(doc))

    async def update_one(self, query, update, upsert=False):
        for row in self.rows:
            if _matches(row, query or {}):
                for key, value in (update or {}).get("$set", {}).items():
                    row[key] = value
                for key, value in (update or {}).get("$inc", {}).items():  # P01-E (R-420-D04): the refund total is $inc'd
                    row[key] = (row.get(key) or 0) + value
                for key, value in (update or {}).get("$push", {}).items():
                    row.setdefault(key, []).append(value)
                return type("UpdateResult", (), {"matched_count": 1})()
        if upsert:
            doc = dict(query or {})
            doc.update((update or {}).get("$set", {}))
            self.rows.append(doc)
        return type("UpdateResult", (), {"matched_count": 0})()


class _FakeDB:
    def __init__(self):
        self.users = _Collection([])
        self.horses = _Collection([])
        self.horse_provider_assignments = _Collection([])
        self.service_providers = _Collection([])
        self.barns = _Collection([])
        self.provider_invoices = _Collection([])
        self.provider_billing_events = _Collection([])
        self.provider_billing_actions = _Collection([])
        self.admin_operations = _Collection([])   # P01-E (R-420-01): the money operations' identity rows

    def __getitem__(self, name):
        return getattr(self, name)


class _FakeStripeObj(dict):
    def to_dict(self):
        return dict(self)


class _FakeStripeClient:
    """Supports the one call shape these refund tests need."""

    def __init__(self, calls):
        self.calls = calls
        self.v1 = self
        self.refunds = type("Refunds", (), {"create": self._refund_create})()

    def _refund_create(self, params, options=None):
        self.calls.append({"kind": "refund", "params": params, "options": options})
        return _FakeStripeObj({"id": "re_test_provider_1", "amount": params.get("amount"), "status": "succeeded",
                               "payment_intent": params.get("payment_intent")})


def _provider_client(user: Dict[str, Any], db: _FakeDB):
    async def get_current_user():
        return dict(user)

    app = FastAPI()
    app.include_router(build_provider_router(db=db, get_current_user=get_current_user), prefix="/api")
    return TestClient(app)


def _admin_client(user: Dict[str, Any], db: _FakeDB):
    async def get_current_user():
        return dict(user)

    app = FastAPI()
    app.include_router(build_admin_router(db=db, get_current_user=get_current_user), prefix="/api")
    return TestClient(app)


def _provider(**overrides):
    row = {"id": "vet-1", "role": "veterinarian", "barn_id": "barn-1", "email": "vet@example.com", "full_name": "Dr. Vet"}
    row.update(overrides)
    return row


def _other_provider(**overrides):
    row = {"id": "vet-2", "role": "veterinarian", "barn_id": "barn-1", "email": "vet2@example.com", "full_name": "Dr. Other"}
    row.update(overrides)
    return row


def _billing_admin(**overrides):
    row = {"id": "billing-admin-1", "platform_role": "billing_admin", "_privileged_session": proven_verdict()}
    row.update(overrides)
    return row


def _paid_invoice(**overrides):
    row = {
        "id": "pinv-1", "barn_id": "barn-1", "owner_id": "owner-1", "provider_user_id": "vet-1",
        "provider_name": "Dr. Vet", "horse_name": "Bella", "total": 100.0, "status": "paid",
        "stripe_payment_intent_id": "pi_test_1", "refunded_amount_cents": 0,
    }
    row.update(overrides)
    return row


def _open_invoice(**overrides):
    row = {
        "id": "pinv-1", "barn_id": "barn-1", "owner_id": "owner-1", "provider_user_id": "vet-1",
        "provider_name": "Dr. Vet", "horse_name": "Bella", "total": 100.0, "status": "open",
    }
    row.update(overrides)
    return row


# ---------------------------------------------------------------------------
# Pure helper
# ---------------------------------------------------------------------------

def test_refundable_cents_basic():
    assert pp.refundable_cents(10000, 3000) == 7000


def test_refundable_cents_floors_at_zero():
    assert pp.refundable_cents(10000, 15000) == 0


# ---------------------------------------------------------------------------
# Provider tier — void
# ---------------------------------------------------------------------------

def test_provider_void_happy_path():
    db = _FakeDB()
    db.provider_invoices.rows.append(_open_invoice())
    client = _provider_client(_provider(), db)

    r = client.post("/api/service-provider/invoices/pinv-1/void", json={"reason": "Client cancelled", "operation_id": "op-test-00001"})

    assert r.status_code == 200, r.text
    assert r.json()["status"] == "void"
    assert db.provider_invoices.rows[0]["void_reason"] == "Client cancelled"
    assert db.provider_billing_actions.rows[0]["tier"] == "provider"
    assert db.provider_billing_actions.rows[0]["action"] == "void"


def test_provider_void_is_idempotent_on_already_void():
    db = _FakeDB()
    db.provider_invoices.rows.append(_open_invoice(status="void"))
    client = _provider_client(_provider(), db)

    r = client.post("/api/service-provider/invoices/pinv-1/void", json={"reason": "again", "operation_id": "op-test-00002"})
    assert r.status_code == 200
    assert r.json()["status"] == "void"
    assert db.provider_billing_actions.rows == []  # no-op logged nothing new


def test_provider_void_rejects_paid_invoice():
    db = _FakeDB()
    db.provider_invoices.rows.append(_paid_invoice())
    client = _provider_client(_provider(), db)

    r = client.post("/api/service-provider/invoices/pinv-1/void", json={"reason": "oops", "operation_id": "op-test-00003"})
    assert r.status_code == 409


def test_provider_void_requires_own_invoice():
    db = _FakeDB()
    db.provider_invoices.rows.append(_open_invoice(provider_user_id="vet-1"))
    client = _provider_client(_other_provider(), db)  # vet-2, not the issuer

    r = client.post("/api/service-provider/invoices/pinv-1/void", json={"reason": "not mine", "operation_id": "op-test-00004"})
    assert r.status_code == 404


# ---------------------------------------------------------------------------
# Provider tier — refund
# ---------------------------------------------------------------------------

def test_provider_refund_rejects_unpaid_invoice():
    db = _FakeDB()
    db.provider_invoices.rows.append(_open_invoice())
    client = _provider_client(_provider(), db)

    r = client.post("/api/service-provider/invoices/pinv-1/refund", json={"reason": "not paid yet", "operation_id": "op-test-00005"})
    assert r.status_code == 409


def test_provider_refund_requires_payment_intent_on_record():
    db = _FakeDB()
    db.provider_invoices.rows.append(_paid_invoice(stripe_payment_intent_id=None))
    client = _provider_client(_provider(), db)

    r = client.post("/api/service-provider/invoices/pinv-1/refund", json={"reason": "missing pi", "operation_id": "op-test-00006"})
    assert r.status_code == 409


def test_provider_refund_full_amount(monkeypatch):
    monkeypatch.setenv("STRIPE_API_KEY", "sk_test_provider_proof")
    calls: List[Dict[str, Any]] = []
    monkeypatch.setattr("routes.service_provider_payments.stripe_client", lambda api_key=None: _FakeStripeClient(calls))
    db = _FakeDB()
    db.provider_invoices.rows.append(_paid_invoice())
    client = _provider_client(_provider(), db)

    r = client.post("/api/service-provider/invoices/pinv-1/refund", json={"reason": "Owner requested", "operation_id": "op-test-00007"})

    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "refunded"
    assert body["amount_cents"] == 10000  # $100.00
    assert body["stripe_refund_id"] == "re_test_provider_1"
    assert calls[0]["kind"] == "refund"
    params = calls[0]["params"]
    assert params["payment_intent"] == "pi_test_1"
    assert params["amount"] == 10000
    assert params["reverse_transfer"] is True
    assert params["refund_application_fee"] is True
    assert db.provider_invoices.rows[0]["status"] == "refunded"
    assert db.provider_invoices.rows[0]["refunded_amount_cents"] == 10000
    ledger = db.provider_billing_actions.rows[0]
    assert ledger["tier"] == "provider"
    assert ledger["action"] == "refund"
    assert ledger["amount_cents"] == 10000


def test_provider_refund_partial_amount_keeps_invoice_paid(monkeypatch):
    monkeypatch.setenv("STRIPE_API_KEY", "sk_test_provider_proof")
    calls: List[Dict[str, Any]] = []
    monkeypatch.setattr("routes.service_provider_payments.stripe_client", lambda api_key=None: _FakeStripeClient(calls))
    db = _FakeDB()
    db.provider_invoices.rows.append(_paid_invoice())
    client = _provider_client(_provider(), db)

    r = client.post("/api/service-provider/invoices/pinv-1/refund",
                    json={"amount_cents": 2500, "reason": "partial goodwill refund", "operation_id": "op-test-00008"})

    assert r.status_code == 200, r.text
    assert r.json()["status"] == "paid"  # not fully refunded
    assert db.provider_invoices.rows[0]["refunded_amount_cents"] == 2500
    assert db.provider_invoices.rows[0]["status"] == "paid"


def test_provider_refund_rejects_amount_over_remaining_balance(monkeypatch):
    monkeypatch.setenv("STRIPE_API_KEY", "sk_test_provider_proof")
    calls: List[Dict[str, Any]] = []
    monkeypatch.setattr("routes.service_provider_payments.stripe_client", lambda api_key=None: _FakeStripeClient(calls))
    db = _FakeDB()
    db.provider_invoices.rows.append(_paid_invoice(refunded_amount_cents=8000))  # only $20 left
    client = _provider_client(_provider(), db)

    r = client.post("/api/service-provider/invoices/pinv-1/refund",
                    json={"amount_cents": 5000, "reason": "too much", "operation_id": "op-test-00009"})
    assert r.status_code == 422
    assert calls == []


def test_provider_refund_requires_own_invoice(monkeypatch):
    monkeypatch.setenv("STRIPE_API_KEY", "sk_test_provider_proof")
    calls: List[Dict[str, Any]] = []
    monkeypatch.setattr("routes.service_provider_payments.stripe_client", lambda api_key=None: _FakeStripeClient(calls))
    db = _FakeDB()
    db.provider_invoices.rows.append(_paid_invoice(provider_user_id="vet-1"))
    client = _provider_client(_other_provider(), db)  # vet-2, not the issuer

    r = client.post("/api/service-provider/invoices/pinv-1/refund", json={"reason": "not mine", "operation_id": "op-test-00010"})
    assert r.status_code == 404
    assert calls == []


def test_provider_refund_live_key_requires_founder_readiness(monkeypatch):
    monkeypatch.setenv("STRIPE_API_KEY", "rk_live_provider_proof")
    monkeypatch.delenv("STRIPE_LIVE_PROVIDER_PAYMENTS_ENABLED", raising=False)
    calls: List[Dict[str, Any]] = []
    monkeypatch.setattr("routes.service_provider_payments.stripe_client", lambda api_key=None: _FakeStripeClient(calls))
    db = _FakeDB()
    db.provider_invoices.rows.append(_paid_invoice())
    client = _provider_client(_provider(), db)

    r = client.post("/api/service-provider/invoices/pinv-1/refund", json={"reason": "live gate", "operation_id": "op-test-00011"})
    assert r.status_code == 503
    assert calls == []


# ---------------------------------------------------------------------------
# Platform tier — override (routes/admin_billing_actions.py)
# ---------------------------------------------------------------------------

def test_admin_void_requires_platform_billing_authority():
    db = _FakeDB()
    db.provider_invoices.rows.append(_open_invoice())
    client = _admin_client({"id": "u", "platform_role": "support_admin", "_privileged_session": proven_verdict()}, db)  # excluded from money movement

    r = client.post("/api/admin/billing/provider-invoices/pinv-1/void", json={"reason": "support poking", "operation_id": "op-test-00012"})
    assert r.status_code == 403


def test_admin_void_overrides_any_provider_invoice():
    db = _FakeDB()
    db.provider_invoices.rows.append(_open_invoice(provider_user_id="vet-2"))  # not the admin's own
    client = _admin_client(_billing_admin(), db)

    r = client.post("/api/admin/billing/provider-invoices/pinv-1/void", json={"reason": "dispute resolution", "operation_id": "op-test-00013"})

    assert r.status_code == 200, r.text
    assert r.json()["status"] == "void"
    ledger = db.provider_billing_actions.rows[0]
    assert ledger["tier"] == "platform"
    assert ledger["performed_by_platform_role"] == "billing_admin"


def test_admin_void_noop_when_already_void():
    db = _FakeDB()
    db.provider_invoices.rows.append(_open_invoice(status="void"))
    client = _admin_client(_billing_admin(), db)

    r = client.post("/api/admin/billing/provider-invoices/pinv-1/void", json={"reason": "again", "operation_id": "op-test-00014"})
    assert r.status_code == 200
    body = r.json()
    assert {k: body[k] for k in ("ok", "noop", "status")} == {"ok": True, "noop": True, "status": "void"}
    assert body["operation_id"]  # P01-E (R-420-D05): a no-op keeps its operation identity and replays


def test_admin_refund_requires_platform_billing_authority(monkeypatch):
    monkeypatch.setenv("STRIPE_API_KEY", "sk_test_provider_proof")
    db = _FakeDB()
    db.provider_invoices.rows.append(_paid_invoice())
    client = _admin_client({"id": "u", "platform_role": "read_only_auditor", "_privileged_session": proven_verdict()}, db)

    r = client.post("/api/admin/billing/provider-invoices/pinv-1/refund", json={"reason": "nope", "operation_id": "op-test-00015"})
    assert r.status_code == 403


def test_admin_refund_overrides_any_provider_invoice(monkeypatch):
    monkeypatch.setenv("STRIPE_API_KEY", "sk_test_provider_proof")
    calls: List[Dict[str, Any]] = []
    monkeypatch.setattr("routes.admin_billing_actions.stripe_client", lambda api_key=None: _FakeStripeClient(calls))
    db = _FakeDB()
    db.provider_invoices.rows.append(_paid_invoice(provider_user_id="vet-2"))  # not the admin's own
    client = _admin_client(_billing_admin(), db)

    r = client.post("/api/admin/billing/provider-invoices/pinv-1/refund",
                    json={"reason": "chargeback resolution", "operation_id": "op-test-00016"})

    assert r.status_code == 200, r.text
    assert r.json()["status"] == "refunded"
    assert calls[0]["params"]["reverse_transfer"] is True
    assert calls[0]["params"]["refund_application_fee"] is True
    ledger = db.provider_billing_actions.rows[0]
    assert ledger["tier"] == "platform"
    assert ledger["performed_by_platform_role"] == "billing_admin"


def test_admin_refund_live_key_requires_founder_readiness(monkeypatch):
    monkeypatch.setenv("STRIPE_API_KEY", "rk_live_provider_proof")
    monkeypatch.delenv("STRIPE_LIVE_PROVIDER_PAYMENTS_ENABLED", raising=False)
    calls: List[Dict[str, Any]] = []
    monkeypatch.setattr("routes.admin_billing_actions.stripe_client", lambda api_key=None: _FakeStripeClient(calls))
    db = _FakeDB()
    db.provider_invoices.rows.append(_paid_invoice())
    client = _admin_client(_billing_admin(), db)

    r = client.post("/api/admin/billing/provider-invoices/pinv-1/refund", json={"reason": "live gate", "operation_id": "op-test-00017"})
    assert r.status_code == 503
    assert calls == []


def test_admin_refund_rejects_unpaid_invoice():
    db = _FakeDB()
    db.provider_invoices.rows.append(_open_invoice())
    client = _admin_client(_billing_admin(), db)

    r = client.post("/api/admin/billing/provider-invoices/pinv-1/refund", json={"reason": "not paid", "operation_id": "op-test-00018"})
    assert r.status_code == 409


def test_admin_actions_404_on_unknown_invoice():
    db = _FakeDB()
    client = _admin_client(_billing_admin(), db)

    r = client.post("/api/admin/billing/provider-invoices/does-not-exist/void", json={"reason": "x", "operation_id": "op-test-00019"})
    assert r.status_code == 404


# P01-E (ADM-005, D-08): the fail-closed audit tier (Assist reads; money,
# messaging and critical actions) refuses unless the store acknowledges the
# row. Give it an in-memory acknowledging store; nothing here asserts on it.
@pytest.fixture(autouse=True)
def _p01e_audit_store(monkeypatch):
    from audit_test_support import fake_audit_store
    fake_audit_store(monkeypatch)

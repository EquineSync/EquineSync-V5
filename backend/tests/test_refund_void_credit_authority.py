"""FD-OPS-024 — two-tier refund/void/credit authority.

Platform tier (routes/admin_billing_actions.py): EquineSync administrators
(the platform-role system — super_admin/platform_admin/billing_admin) issue
refund/credit/void against EquineSync's own subscription billing, via a real
scoped Stripe client, gated behind the same "founder readiness" live-key
kill-switch pattern already proven for Checkout/Portal.

Barn tier (routes/billing.py): Barn Owner / Barn Manager / trainer accounts
issue refund/credit/void against their own client invoices. Bookkeeping-only
(no payment processor at this tier, per that module's own scope note).

No live Mongo, no live Stripe, no network — a fake DB + a fake Stripe client,
mirroring the pattern established by test_stripe_test_mode_activation_proof.py.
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

from core.helpers import clean, new_id  # noqa: E402
from routes.admin_billing_actions import build_router as build_admin_actions_router  # noqa: E402
from routes.billing import build_router as build_billing_router  # noqa: E402


# ---------------------------------------------------------------------------
# Shared fake DB primitives (mirrors tests/test_stripe_test_mode_activation_proof.py)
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
        actual = _value(doc, key)
        if isinstance(expected, dict) and "$exists" in expected:
            parent = doc
            exists = True
            for part in key.split("."):
                if not isinstance(parent, dict) or part not in parent:
                    exists = False
                    break
                parent = parent[part]
            if exists != expected["$exists"]:
                return False
        elif isinstance(expected, dict) and "$in" in expected:
            if actual not in expected["$in"]:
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
        # Accept both the bare (field, direction) call and Motor-style
        # .sort([(field, direction), ...]) — sort by the first key only,
        # which is all these tests need.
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
        self.insert_calls: List[Dict[str, Any]] = []
        self.update_calls: List[Dict[str, Any]] = []

    async def find_one(self, query, projection=None):
        for row in self.rows:
            if _matches(row, query or {}):
                return _project(row, projection)
        return None

    def find(self, query=None, projection=None):
        return _Cursor([row for row in self.rows if _matches(row, query or {})], projection)

    async def insert_one(self, doc):
        self.insert_calls.append(dict(doc))
        self.rows.append(dict(doc))

    async def update_one(self, query, update, upsert=False):
        self.update_calls.append({"query": dict(query), "update": dict(update)})
        for row in self.rows:
            if _matches(row, query or {}):
                row.update((update or {}).get("$set", {}))
                for field, increment in (update or {}).get("$inc", {}).items():
                    row[field] = row.get(field, 0) + increment
                return type("UpdateResult", (), {"matched_count": 1, "acknowledged": True})()
        return type("UpdateResult", (), {"matched_count": 0, "acknowledged": True})()

    async def count_documents(self, query):
        return len([row for row in self.rows if _matches(row, query or {})])


class _FakeDB:
    def __init__(self):
        self.subscriptions = _Collection([])
        self.payments = _Collection([])
        self.billing_actions = _Collection([])
        self.admin_operations = _Collection([])   # P01-E (R-420-01): the money operations' identity rows
        self.invoices = _Collection([])
        self.invoice_financial_commands = _Collection([])
        self.barn_privilege_grants = _Collection([])

    def __getitem__(self, name):
        return getattr(self, name)


class _FakeStripeObj(dict):
    def to_dict(self):
        return dict(self)


class _FakeStripeClient:
    """Supports the three call shapes admin_billing_actions.py makes."""

    def __init__(self, calls):
        self.calls = calls
        self.v1 = self
        self.refunds = type("Refunds", (), {"create": self._refund_create})()
        self.subscriptions = type("Subs", (), {"cancel": self._sub_cancel})()
        # stripe-python 15 exposes balance transactions as a sub-service (F-P01E-1)
        self.customers = type("Customers", (), {
            "balance_transactions": type("BalanceTransactions", (), {"create": self._balance_txn})(),
        })()

    def _refund_create(self, params, options=None):
        self.calls.append({"kind": "refund", "params": params, "options": options})
        # a Stripe refund object always carries a status; the route judges it (R-420-D02)
        return _FakeStripeObj({"id": "re_test_1", "amount": params.get("amount"), "status": "succeeded",
                               "payment_intent": params.get("payment_intent")})

    def _sub_cancel(self, subscription_id, params=None, options=None):
        self.calls.append({"kind": "cancel", "id": subscription_id, "params": params, "options": options})
        return _FakeStripeObj({"id": subscription_id, "status": "canceled"})

    def _balance_txn(self, customer_id, params=None, options=None):
        self.calls.append({"kind": "balance_txn", "customer_id": customer_id, "params": params, "options": options})
        return _FakeStripeObj({"id": "cbtxn_test_1", "amount": params.get("amount"), "customer": customer_id,
                               "currency": params.get("currency")})


def _admin_actions_client(user: Dict[str, Any], db: _FakeDB | None = None):
    fake_db = db or _FakeDB()

    async def get_current_user():
        return dict(user)

    app = FastAPI()
    app.include_router(build_admin_actions_router(db=fake_db, get_current_user=get_current_user), prefix="/api")
    return TestClient(app), fake_db


# ---------------------------------------------------------------------------
# Platform tier — routes/admin_billing_actions.py
# ---------------------------------------------------------------------------

def _sub_row(**overrides):
    row = {
        "stripe_subscription_id": "sub_proof_1",
        "stripe_customer_id": "cus_proof_1",
        "status": "active",
        "currency": "usd",
    }
    row.update(overrides)
    return row


def _payment_row(**overrides):
    row = {
        "stripe_payment_intent_id": "pi_proof_1",
        "subscription_id": "sub_proof_1",
        "status": "succeeded",
        "amount_cents": 7900,
        "processed_at": "2026-01-01T00:00:00+00:00",
    }
    row.update(overrides)
    return row


def test_refund_requires_platform_billing_authority(monkeypatch):
    monkeypatch.delenv("STRIPE_API_KEY", raising=False)
    db = _FakeDB()
    db.subscriptions.rows.append(_sub_row())
    db.payments.rows.append(_payment_row())
    client, _ = _admin_actions_client({"id": "u1", "role": "admin"}, db)

    r = client.post("/api/admin/billing/subscriptions/sub_proof_1/refund", json={"reason": "duplicate charge", "operation_id": "op-test-00001"})
    assert r.status_code == 403, r.text
    assert "Platform billing authority required" in r.json()["detail"]


def test_refund_404_for_unknown_subscription(monkeypatch):
    monkeypatch.delenv("STRIPE_API_KEY", raising=False)
    client, _ = _admin_actions_client({"id": "u1", "platform_role": "billing_admin", "_privileged_session": proven_verdict()})
    r = client.post("/api/admin/billing/subscriptions/sub_missing/refund", json={"reason": "n/a", "operation_id": "op-test-00002"})
    assert r.status_code == 404


def test_refund_409_without_a_successful_payment(monkeypatch):
    monkeypatch.delenv("STRIPE_API_KEY", raising=False)
    db = _FakeDB()
    db.subscriptions.rows.append(_sub_row())
    client, _ = _admin_actions_client({"id": "u1", "platform_role": "billing_admin", "_privileged_session": proven_verdict()}, db)
    r = client.post("/api/admin/billing/subscriptions/sub_proof_1/refund", json={"reason": "n/a", "operation_id": "op-test-00003"})
    assert r.status_code == 409
    assert "No successful payment" in r.json()["detail"]


def test_full_refund_test_key_succeeds_and_updates_ledger(monkeypatch):
    monkeypatch.setenv("STRIPE_API_KEY", "sk_test_refund_proof")
    calls: List[Dict[str, Any]] = []
    monkeypatch.setattr(
        "routes.admin_billing_actions.stripe_client",
        lambda api_key=None: _FakeStripeClient(calls),
    )
    db = _FakeDB()
    db.subscriptions.rows.append(_sub_row())
    db.payments.rows.append(_payment_row())
    client, _ = _admin_actions_client({"id": "billing-admin-1", "platform_role": "billing_admin", "_privileged_session": proven_verdict()}, db)

    r = client.post("/api/admin/billing/subscriptions/sub_proof_1/refund", json={"reason": "goodwill refund", "operation_id": "op-test-00004"})

    assert r.status_code == 200, r.text
    body = r.json()
    assert body["stripe_refund_id"] == "re_test_1"
    assert body["amount_cents"] == 7900
    assert [c["kind"] for c in calls] == ["refund"]
    assert calls[0]["params"]["payment_intent"] == "pi_proof_1"
    assert calls[0]["params"]["amount"] == 7900
    assert db.payments.rows[0]["status"] == "refunded"
    assert db.payments.rows[0]["refunded_amount_cents"] == 7900
    assert len(db.billing_actions.rows) == 1
    assert db.billing_actions.rows[0]["action"] == "refund"
    assert db.billing_actions.rows[0]["is_live"] is False


def test_partial_refund_then_overrefund_is_rejected(monkeypatch):
    monkeypatch.setenv("STRIPE_API_KEY", "sk_test_refund_proof")
    calls: List[Dict[str, Any]] = []
    monkeypatch.setattr(
        "routes.admin_billing_actions.stripe_client",
        lambda api_key=None: _FakeStripeClient(calls),
    )
    db = _FakeDB()
    db.subscriptions.rows.append(_sub_row())
    db.payments.rows.append(_payment_row(amount_cents=10000))
    client, _ = _admin_actions_client({"id": "billing-admin-1", "platform_role": "billing_admin", "_privileged_session": proven_verdict()}, db)

    first = client.post("/api/admin/billing/subscriptions/sub_proof_1/refund",
                        json={"amount_cents": 4000, "reason": "partial", "operation_id": "op-test-00005"})
    assert first.status_code == 200, first.text
    assert db.payments.rows[0]["refunded_amount_cents"] == 4000
    assert db.payments.rows[0]["status"] == "succeeded"  # not fully refunded yet

    over = client.post("/api/admin/billing/subscriptions/sub_proof_1/refund",
                       json={"amount_cents": 7000, "reason": "too much", "operation_id": "op-test-00006"})
    assert over.status_code == 422
    assert "remaining refundable balance" in over.json()["detail"]


def test_live_refund_is_blocked_by_default(monkeypatch):
    monkeypatch.setenv("STRIPE_API_KEY", "rk_live_refund_proof")
    monkeypatch.delenv("STRIPE_LIVE_REFUND_ENABLED", raising=False)
    calls: List[Dict[str, Any]] = []
    monkeypatch.setattr(
        "routes.admin_billing_actions.stripe_client",
        lambda api_key=None: _FakeStripeClient(calls),
    )
    db = _FakeDB()
    db.subscriptions.rows.append(_sub_row())
    db.payments.rows.append(_payment_row())
    client, _ = _admin_actions_client({"id": "billing-admin-1", "platform_role": "billing_admin", "_privileged_session": proven_verdict()}, db)

    r = client.post("/api/admin/billing/subscriptions/sub_proof_1/refund", json={"reason": "n/a", "operation_id": "op-test-00007"})
    assert r.status_code == 503, r.text
    assert "founder readiness approval" in r.json()["detail"]
    assert calls == []


def test_void_is_idempotent_when_already_canceled(monkeypatch):
    monkeypatch.delenv("STRIPE_API_KEY", raising=False)
    db = _FakeDB()
    db.subscriptions.rows.append(_sub_row(status="canceled"))
    client, _ = _admin_actions_client({"id": "billing-admin-1", "platform_role": "billing_admin", "_privileged_session": proven_verdict()}, db)

    r = client.post("/api/admin/billing/subscriptions/sub_proof_1/void", json={"reason": "test", "operation_id": "op-test-00008"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert {k: body[k] for k in ("ok", "noop", "status")} == {"ok": True, "noop": True, "status": "canceled"}
    assert body["operation_id"]  # P01-E (R-420-D05): a no-op keeps its operation identity and replays


def test_void_test_key_cancels_and_logs(monkeypatch):
    monkeypatch.setenv("STRIPE_API_KEY", "sk_test_void_proof")
    calls: List[Dict[str, Any]] = []
    monkeypatch.setattr(
        "routes.admin_billing_actions.stripe_client",
        lambda api_key=None: _FakeStripeClient(calls),
    )
    db = _FakeDB()
    db.subscriptions.rows.append(_sub_row())
    client, _ = _admin_actions_client({"id": "billing-admin-1", "platform_role": "super_admin", "_privileged_session": proven_verdict()}, db)

    r = client.post("/api/admin/billing/subscriptions/sub_proof_1/void", json={"reason": "TOS violation", "operation_id": "op-test-00009"})
    assert r.status_code == 200, r.text
    assert [c["kind"] for c in calls] == ["cancel"]
    assert db.subscriptions.rows[0]["status"] == "canceled"
    assert db.subscriptions.rows[0]["void_reason"] == "TOS violation"
    assert db.billing_actions.rows[0]["action"] == "void"


def test_live_void_requires_founder_readiness(monkeypatch):
    monkeypatch.setenv("STRIPE_API_KEY", "sk_live_void_proof")
    monkeypatch.delenv("STRIPE_LIVE_VOID_ENABLED", raising=False)
    calls: List[Dict[str, Any]] = []
    monkeypatch.setattr(
        "routes.admin_billing_actions.stripe_client",
        lambda api_key=None: _FakeStripeClient(calls),
    )
    db = _FakeDB()
    db.subscriptions.rows.append(_sub_row())
    client, _ = _admin_actions_client({"id": "billing-admin-1", "platform_role": "platform_admin", "_privileged_session": proven_verdict()}, db)

    r = client.post("/api/admin/billing/subscriptions/sub_proof_1/void", json={"reason": "n/a", "operation_id": "op-test-00010"})
    assert r.status_code == 503, r.text
    assert calls == []


def test_credit_requires_stripe_customer(monkeypatch):
    monkeypatch.delenv("STRIPE_API_KEY", raising=False)
    db = _FakeDB()
    db.subscriptions.rows.append(_sub_row(stripe_customer_id=None))
    client, _ = _admin_actions_client({"id": "billing-admin-1", "platform_role": "billing_admin", "_privileged_session": proven_verdict()}, db)

    r = client.post("/api/admin/billing/subscriptions/sub_proof_1/credit",
                    json={"amount_cents": 500, "reason": "service outage", "operation_id": "op-test-00011"})
    assert r.status_code == 409


def test_credit_test_key_sends_negative_balance_amount(monkeypatch):
    monkeypatch.setenv("STRIPE_API_KEY", "sk_test_credit_proof")
    calls: List[Dict[str, Any]] = []
    monkeypatch.setattr(
        "routes.admin_billing_actions.stripe_client",
        lambda api_key=None: _FakeStripeClient(calls),
    )
    db = _FakeDB()
    db.subscriptions.rows.append(_sub_row())
    client, _ = _admin_actions_client({"id": "billing-admin-1", "platform_role": "billing_admin", "_privileged_session": proven_verdict()}, db)

    r = client.post("/api/admin/billing/subscriptions/sub_proof_1/credit",
                    json={"amount_cents": 1500, "reason": "service outage credit", "operation_id": "op-test-00012"})
    assert r.status_code == 200, r.text
    assert calls[0]["kind"] == "balance_txn"
    assert calls[0]["customer_id"] == "cus_proof_1"
    assert calls[0]["params"]["amount"] == -1500
    assert db.billing_actions.rows[0]["action"] == "credit"


def test_support_admin_and_read_only_auditor_cannot_move_money(monkeypatch):
    monkeypatch.delenv("STRIPE_API_KEY", raising=False)
    db = _FakeDB()
    db.subscriptions.rows.append(_sub_row())
    for platform_role in ("support_admin", "read_only_auditor"):
        client, _ = _admin_actions_client({"id": "u", "platform_role": platform_role}, db)
        r = client.post("/api/admin/billing/subscriptions/sub_proof_1/void", json={"reason": "n/a", "operation_id": "op-test-00013"})
        assert r.status_code == 403, (platform_role, r.text)


# ---------------------------------------------------------------------------
# Barn tier — routes/billing.py (invoice void/refund/credit)
# ---------------------------------------------------------------------------

async def _fake_list_collection(coll, query=None, sort_field=None, limit=500):
    raise AssertionError("list_collection should not be called by these tests")


def _billing_client(user: Dict[str, Any], db: _FakeDB | None = None):
    fake_db = db or _FakeDB()

    async def get_current_user():
        return dict(user)

    app = FastAPI()
    app.include_router(build_billing_router(
        db=fake_db, get_current_user=get_current_user,
        list_collection=_fake_list_collection, clean=clean, new_id=new_id,
    ), prefix="/api")
    return TestClient(app), fake_db


def _owner(role="barn_owner", barn_id="barn-1"):
    return {"id": "u-owner", "role": role, "barn_id": barn_id}


def _invoice_row(**overrides):
    row = {
        "id": "inv-1",
        "barn_id": "barn-1",
        "owner_id": "owner-1",
        "total": 100.0,
        "status": "paid",
        "due_date": "2026-01-01",
    }
    row.update(overrides)
    return row


def test_barn_tier_void_requires_financial_role():
    db = _FakeDB()
    db.invoices.rows.append(_invoice_row(status="open"))
    client, _ = _billing_client({"id": "u", "role": "horse_owner", "barn_id": "barn-1"}, db)
    r = client.post("/api/invoices/inv-1/void", json={"reason": "test", "operation_id": "op-test-00014"})
    assert r.status_code == 403


def _grant_invoice_authority(db, user):
    db.barn_privilege_grants.rows.append({"id": "bpg-1", "barn_id": user.get("barn_id") or "primary", "kind": "invoice_authority",
                                          "grantee_user_id": user["id"], "status": "active"})


def test_a_trainer_without_the_facilitys_grant_cannot_void_refund_or_credit():
    """FD-2026-10-02-43 item 6: over the facility's invoices a trainer holds
    authority only while the facility's owner or manager has named them; a
    revoked grant ends it. Their own program needs no grant."""
    db = _FakeDB()
    db.invoices.rows.append(_invoice_row(status="open"))
    trainer = _owner(role="trainer")
    client, _ = _billing_client(trainer, db)
    assert client.post("/api/invoices/inv-1/void", json={"reason": "x", "operation_id": "op-test-00015"}).status_code == 403
    assert client.post("/api/invoices/inv-1/refund", json={"amount": 1, "reason": "x", "operation_id": "op-test-00016"}).status_code == 403
    assert client.post("/api/invoices/inv-1/credit", json={"amount": 1, "reason": "x", "operation_id": "op-test-00017"}).status_code == 403
    assert db.invoices.rows[0]["status"] == "open"
    _grant_invoice_authority(db, trainer)
    db.barn_privilege_grants.rows[0]["status"] = "revoked"
    assert client.post("/api/invoices/inv-1/void", json={"reason": "x", "operation_id": "op-test-00018"}).status_code == 403
    db.invoices.rows[0]["created_by_user_id"] = trainer["id"]  # the trainer's own program
    assert client.post("/api/invoices/inv-1/void", json={"reason": "my own invoice", "operation_id": "op-test-00019"}).status_code == 200


def test_barn_tier_trainer_and_barn_owner_can_void_open_invoice():
    for role in ("trainer", "barn_owner"):
        db = _FakeDB()
        db.invoices.rows.append(_invoice_row(status="open"))
        if role == "trainer":
            _grant_invoice_authority(db, _owner(role=role))
        client, _ = _billing_client(_owner(role=role), db)
        r = client.post("/api/invoices/inv-1/void", json={"reason": "cancelled service", "operation_id": "op-test-00020"})
        assert r.status_code == 200, (role, r.text)
        assert r.json()["status"] == "void"
        assert r.json()["void_reason"] == "cancelled service"


def test_barn_tier_cannot_void_a_paid_invoice():
    db = _FakeDB()
    db.invoices.rows.append(_invoice_row(status="paid"))
    client, _ = _billing_client(_owner(), db)
    r = client.post("/api/invoices/inv-1/void", json={"reason": "test", "operation_id": "op-test-00021"})
    assert r.status_code == 409


def test_barn_tier_void_is_idempotent():
    db = _FakeDB()
    db.invoices.rows.append(_invoice_row(status="void"))
    client, _ = _billing_client(_owner(), db)
    r = client.post("/api/invoices/inv-1/void", json={"reason": "again", "operation_id": "op-test-00022"})
    assert r.status_code == 200
    assert r.json()["status"] == "void"


def test_barn_tier_refund_full_then_overrefund_rejected():
    db = _FakeDB()
    db.invoices.rows.append(_invoice_row(status="paid", total=100.0))
    _grant_invoice_authority(db, _owner(role="trainer"))
    client, _ = _billing_client(_owner(role="trainer"), db)

    partial = client.post("/api/invoices/inv-1/refund", json={"amount": 40, "reason": "partial refund", "operation_id": "op-test-00023"})
    assert partial.status_code == 200, partial.text
    assert partial.json()["status"] == "paid"
    assert partial.json()["refunded_amount"] == 40

    full = client.post("/api/invoices/inv-1/refund", json={"reason": "remainder", "operation_id": "op-test-00024"})
    assert full.status_code == 200, full.text
    assert full.json()["status"] == "refunded"
    assert full.json()["refunded_amount"] == 100

    over = client.post("/api/invoices/inv-1/refund", json={"amount": 1, "reason": "too much", "operation_id": "op-test-00025"})
    assert over.status_code == 422


def test_barn_tier_cannot_refund_an_open_invoice():
    db = _FakeDB()
    db.invoices.rows.append(_invoice_row(status="open"))
    client, _ = _billing_client(_owner(), db)
    r = client.post("/api/invoices/inv-1/refund", json={"reason": "n/a", "operation_id": "op-test-00026"})
    assert r.status_code == 409


def test_barn_tier_credit_creates_linked_negative_invoice():
    db = _FakeDB()
    db.invoices.rows.append(_invoice_row(status="paid", total=250.0, owner_id="owner-9"))
    client, _ = _billing_client(_owner(role="barn_manager"), db)

    r = client.post("/api/invoices/inv-1/credit", json={"amount": 50, "reason": "loyalty credit", "operation_id": "op-test-00027"})
    assert r.status_code == 200, r.text
    credit = r.json()
    assert credit["total"] == -50
    assert credit["status"] == "credit"
    assert credit["credit_for_invoice_id"] == "inv-1"
    assert credit["owner_id"] == "owner-9"
    # original invoice is untouched
    original = db.invoices.rows[0]
    assert original["status"] == "paid"
    assert original["total"] == 250.0


# ---------------------------------------------------------------------------
# G1 close-out A3: the bookkeeping refund's balance update is compare-and-set
# ---------------------------------------------------------------------------

class _StaleReadCollection(_Collection):
    """Serves a stale snapshot for the next N reads, so a second refund can
    be started against the balance as it was before a concurrent refund."""

    def __init__(self, rows=None):
        super().__init__(rows)
        self.stale_reads: list = []

    async def find_one(self, query, projection=None):
        if self.stale_reads:
            return dict(self.stale_reads.pop(0))
        return await super().find_one(query, projection)


def _race_db():
    db = _FakeDB()
    db.invoices = _StaleReadCollection([_invoice_row(status="paid", total=100.0)])
    return db


def test_bookkeeping_refund_lost_race_is_revalidated_not_overwritten():
    db = _race_db()
    client, _ = _billing_client(_owner(role="barn_manager"), db)
    before = dict(db.invoices.rows[0])
    assert client.post("/api/invoices/inv-1/refund", json={"amount": 60, "reason": "first", "operation_id": "op-test-00028"}).status_code == 200
    # A second actor read the invoice before the first refund landed.
    db.invoices.stale_reads = [before]
    stale = client.post("/api/invoices/inv-1/refund", json={"amount": 60, "reason": "second, stale", "operation_id": "op-test-00029"})
    assert stale.status_code == 409, stale.text  # stale command cannot claim or replay
    assert db.invoices.rows[0]["refunded_amount"] == 60  # first refund not overwritten
    over = client.post("/api/invoices/inv-1/refund", json={"amount": 60, "reason": "second, refreshed", "operation_id": "op-test-00030"})
    assert over.status_code == 422, over.text  # new request sees only 40 remaining
    claims = [c["query"] for c in db.invoices.update_calls if "$inc" in c["update"]]
    assert len(claims) == 2
    assert all(q["refunded_amount"] == {"$exists": False} for q in claims)
    assert all(q["financial_revision"] == {"$exists": False} for q in claims)
    assert len(db.invoice_financial_commands.rows) == 1  # rejected requests had no effect
    assert db.invoice_financial_commands.rows[0]["state"] == "complete"


def test_bookkeeping_refund_lost_race_requires_refresh_before_applying_within_balance():
    db = _race_db()
    client, _ = _billing_client(_owner(role="barn_manager"), db)
    before = dict(db.invoices.rows[0])
    assert client.post("/api/invoices/inv-1/refund", json={"amount": 60, "reason": "first", "operation_id": "op-test-00031"}).status_code == 200
    db.invoices.stale_reads = [before]
    stale = client.post("/api/invoices/inv-1/refund", json={"amount": 30, "reason": "second, stale", "operation_id": "op-test-00032"})
    assert stale.status_code == 409, stale.text
    assert db.invoices.rows[0]["refunded_amount"] == 60
    assert len(db.invoice_financial_commands.rows) == 1
    ok = client.post("/api/invoices/inv-1/refund", json={"amount": 30, "reason": "second, refreshed", "operation_id": "op-test-00033"})
    assert ok.status_code == 200, ok.text
    assert ok.json()["refunded_amount"] == 90 and ok.json()["status"] == "paid"
    claims = [c["query"] for c in db.invoices.update_calls if "$inc" in c["update"]]
    assert [q["refunded_amount"] for q in claims] == [{"$exists": False}, {"$exists": False}, 60]
    assert db.invoices.rows[0]["financial_revision"] == 2
    assert len(db.invoice_financial_commands.rows) == 2
    assert all(command["state"] == "complete" for command in db.invoice_financial_commands.rows)


# P01-E (ADM-005, D-08): the fail-closed audit tier (Assist reads; money,
# messaging and critical actions) refuses unless the store acknowledges the
# row. Give it an in-memory acknowledging store; nothing here asserts on it.
@pytest.fixture(autouse=True)
def _p01e_audit_store(monkeypatch):
    from audit_test_support import fake_audit_store
    fake_audit_store(monkeypatch)

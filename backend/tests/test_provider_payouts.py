"""FD-2026-09-19-01 slot (d) and its tripwire: payouts Stripe reports on a
provider's Connected Account are recorded by the provider-payments webhook,
summarised on the provider's connect status, and listed for the platform
admin with the first-payout outcome.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

os.environ.setdefault("MONGO_URL", "mongodb" + "://127.0.0.1:27017/?serverSelectionTimeoutMS=3000")
os.environ.setdefault("DB_NAME", "test_database")
BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))
if str(BACKEND / "tests") not in sys.path:
    sys.path.insert(0, str(BACKEND / "tests"))

from test_provider_kyc_eligibility import (  # noqa: E402
    BILLING_ADMIN, VET, _DB, _capture_audit, _client, _webhook_client, build_admin_router, build_provider_router,
)
from core import provider_payouts as payouts  # noqa: E402
import pytest  # noqa: E402
from audit_test_support import fake_audit_store  # noqa: E402


@pytest.fixture(autouse=True)
def _acknowledging_audit_store(monkeypatch):
    """P01-E2 (D-08a): the payouts backfill is a fail-closed financial
    reconciliation (intent row before the Stripe read), so the fake app gets an in-memory
    acknowledging audit store; the row is refused with 503 otherwise."""
    return fake_audit_store(monkeypatch)


ACCOUNT = "acct_proof"


def _ts(year, month, day):
    from datetime import datetime, timezone
    return int(datetime(year, month, day, tzinfo=timezone.utc).timestamp())


T_CREATED, T_ARRIVES = _ts(2026, 9, 21), _ts(2026, 9, 22)
T_CREATED_2, T_ARRIVES_2 = _ts(2026, 9, 23), _ts(2026, 9, 24)


def _payout_event(event_id: str, event_type: str, **obj):
    body = {"id": "po_1", "object": "payout", "amount": 2463, "currency": "usd", "status": "pending",
            "arrival_date": T_ARRIVES, "created": T_CREATED, "method": "standard", "type": "bank_account",
            "automatic": True, "destination": {"object": "bank_account", "last4": "6789"}}
    body.update(obj)
    return {"id": event_id, "type": event_type, "account": ACCOUNT, "data": {"object": body}}


def _seed(db: _DB):
    db.users.rows.append({**VET, "stripe_connect_account_id": ACCOUNT, "stripe_connect_status": "active"})


def test_payout_events_are_recorded_against_the_provider_and_audited(monkeypatch):
    monkeypatch.delenv("STRIPE_PROVIDER_WEBHOOK_SECRET", raising=False)
    monkeypatch.delenv("STRIPE_PROVIDER_CONNECT_WEBHOOK_SECRET", raising=False)
    captured = _capture_audit(monkeypatch)
    db = _DB()
    _seed(db)
    client = _webhook_client(db)

    assert client.post("/api/webhook/stripe-provider-payments", json=_payout_event("evt_1", "payout.created")).json() == {"ok": True}
    row = db.provider_payouts.rows[0]
    assert row["id"] == "po_1" and row["account_id"] == ACCOUNT
    assert row["owner_kind"] == "individual" and row["owner_id"] == "vet-1"
    assert row["status"] == "pending" and row["amount_cents"] == 2463 and row["currency"] == "usd"
    assert row["arrival_date"].startswith("2026-09-22") and row["automatic"] is True
    assert row["destination_label"] == "bank_account ****6789"
    assert row["first_seen_at"] and row["last_event_type"] == "payout.created"

    assert client.post("/api/webhook/stripe-provider-payments", json=_payout_event("evt_2", "payout.paid", status="paid")).json() == {"ok": True}
    assert len(db.provider_payouts.rows) == 1
    assert db.provider_payouts.rows[0]["status"] == "paid"
    assert db.provider_payouts.rows[0]["last_event_type"] == "payout.paid"

    # A duplicate delivery of the paid event changes nothing and is answered as a duplicate.
    assert client.post("/api/webhook/stripe-provider-payments", json=_payout_event("evt_2", "payout.paid", status="paid")).json() == {"ok": True, "duplicate": True}
    # A late-arriving earlier-stage event never regresses a terminal status.
    client.post("/api/webhook/stripe-provider-payments", json=_payout_event("evt_3", "payout.updated", status="in_transit"))
    assert db.provider_payouts.rows[0]["status"] == "paid"

    actions = [c["action"] for c in captured]
    assert actions == ["provider.payout.created", "provider.payout.paid", "provider.payout.updated"]
    assert captured[1]["resource_type"] == "provider_payout" and captured[1]["resource_id"] == "po_1"
    assert captured[1]["metadata"]["status"] == "paid" and "destination" not in captured[1]["metadata"]


def test_failed_first_payout_is_the_tripwire_signal_on_connect_status_and_admin(monkeypatch):
    monkeypatch.delenv("STRIPE_PROVIDER_WEBHOOK_SECRET", raising=False)
    monkeypatch.delenv("STRIPE_PROVIDER_CONNECT_WEBHOOK_SECRET", raising=False)
    _capture_audit(monkeypatch)
    db = _DB()
    _seed(db)
    hook = _webhook_client(db)
    hook.post("/api/webhook/stripe-provider-payments", json=_payout_event("evt_a", "payout.created"))
    hook.post("/api/webhook/stripe-provider-payments", json=_payout_event(
        "evt_b", "payout.failed", status="failed", failure_code="account_closed", failure_message="The bank account has been closed."))
    hook.post("/api/webhook/stripe-provider-payments", json=_payout_event(
        "evt_c", "payout.paid", id="po_2", status="paid", created=T_CREATED_2, arrival_date=T_ARRIVES_2, amount=1000))

    status = _client(build_provider_router, db.users.rows[0], db).get("/api/service-provider/connect/status").json()
    summary = status["payouts"]
    assert summary["count"] == 2 and summary["counts_by_status"] == {"failed": 1, "paid": 1}
    assert summary["first"]["id"] == "po_1" and summary["first"]["status"] == "failed"
    assert summary["first"]["failure_code"] == "account_closed"
    assert summary["last"]["id"] == "po_2" and summary["last"]["status"] == "paid"
    assert summary["first_payout_failed"] is True and summary["any_failed"] is True

    admin = _client(build_admin_router, BILLING_ADMIN, db)
    roster = admin.get("/api/admin/billing/kyc/accounts").json()
    item = next(i for i in roster["items"] if i["id"] == "vet-1")
    assert item["payouts"]["first_payout_failed"] is True and item["payouts"]["count"] == 2

    detail = admin.get("/api/admin/billing/kyc/accounts/individual/vet-1").json()
    assert [p["id"] for p in detail["payouts"]] == ["po_2", "po_1"]
    assert detail["payout_summary"]["first"]["id"] == "po_1"
    assert "destination" not in detail["payouts"][0] and detail["payouts"][1]["destination_label"] == "bank_account ****6789"


def test_a_payout_for_an_unknown_account_is_kept_without_an_owner(monkeypatch):
    monkeypatch.delenv("STRIPE_PROVIDER_WEBHOOK_SECRET", raising=False)
    monkeypatch.delenv("STRIPE_PROVIDER_CONNECT_WEBHOOK_SECRET", raising=False)
    _capture_audit(monkeypatch)
    db = _DB()
    hook = _webhook_client(db)
    hook.post("/api/webhook/stripe-provider-payments", json={**_payout_event("evt_x", "payout.paid", status="paid"), "account": "acct_stranger"})
    row = db.provider_payouts.rows[0]
    assert row["account_id"] == "acct_stranger" and row["owner_kind"] is None and row["owner_id"] is None


def test_non_payout_events_and_empty_objects_are_ignored_by_the_recorder():
    import asyncio
    db = _DB()
    assert asyncio.run(payouts.record_payout_event(db, {"id": "evt", "type": "account.updated", "data": {"object": {"id": "acct"}}})) is None
    assert asyncio.run(payouts.record_payout_event(db, {"id": "evt", "type": "payout.paid", "data": {"object": {}}})) is None
    assert db.provider_payouts.rows == []
    assert asyncio.run(payouts.payout_summary(db, None)) == {
        "count": 0, "counts_by_status": {}, "first": None, "last": None, "first_payout_failed": False, "any_failed": False}


def test_connected_account_endpoints_subscribe_to_payout_events_in_the_plan():
    """The cutover plan's webhook table and the runbook name the payout
    events the connected-account endpoints must carry."""
    root = BACKEND.parent
    plan = (root / "docs" / "V5_PRODUCTION_CUTOVER_PLAN.md").read_text(encoding="utf-8")
    assert "`payout.paid`" in plan and "`payout.failed`" in plan
    route = (BACKEND / "routes" / "service_provider_payments.py").read_text(encoding="utf-8")
    assert "payouts.is_payout_event(event_type)" in route and "record_payout_event" in route
    ui = (root / "frontend" / "src" / "pages" / "admin" / "AdminBilling.jsx").read_text(encoding="utf-8")
    assert 'key: "kyc"' in ui and "first_payout_failed" in ui
    panel = (root / "frontend" / "src" / "components" / "ConnectStatusPanel.jsx").read_text(encoding="utf-8")
    assert "data.payouts" in panel


def test_concurrent_delivery_of_one_payout_event_leaves_one_row():
    """F-25-10 (2 Oct 2026): three Connect endpoints may deliver the same
    payout event at once. The insert that loses the unique-index race writes
    the same fields onto the winner's row instead of failing the webhook."""
    import asyncio
    from pymongo.errors import DuplicateKeyError
    from core import provider_payouts as payouts

    class _Coll:
        def __init__(self):
            self.rows = [{"id": "po_race", "status": "paid", "last_event_id": "evt_other"}]
            self.hide_once = True
            self.updates = []
        async def find_one(self, query, projection=None):
            if self.hide_once and query.get("id") == "po_race":
                self.hide_once = False   # the racing writer has not committed yet
                return None
            return next((dict(r) for r in self.rows if all(r.get(k) == v for k, v in query.items())), None)
        async def insert_one(self, doc):
            raise DuplicateKeyError("E11000 duplicate key")
        async def update_one(self, query, update, upsert=False):
            self.updates.append(update)
            for r in self.rows:
                if r["id"] == query["id"]:
                    r.update(update.get("$set", {}))

    class _DB:
        def __init__(self):
            self.colls = {payouts.COLLECTION: _Coll()}
        def __getitem__(self, name):
            return self.colls.setdefault(name, _Coll())
        def __getattr__(self, name):
            return self[name]

    db = _DB()
    event = {"id": "evt_race", "type": "payout.paid",
             "data": {"object": {"id": "po_race", "amount": 99, "currency": "usd", "status": "paid"}}}

    stored = asyncio.run(payouts.record_payout_event(db, event))

    rows = db[payouts.COLLECTION].rows
    assert len(rows) == 1 and rows[0]["amount_cents"] == 99 and rows[0]["last_event_id"] == "evt_race"
    assert stored["id"] == "po_race"


def test_operator_backfill_records_past_payouts_from_stripe(monkeypatch):
    """FD-2026-10-02-41 (F-25-10): a payout from before any endpoint subscribed
    is read from Stripe on the connected account and recorded once."""
    db = _DB()
    _seed(db)
    calls = []

    class _Payouts:
        def list(self, params=None, options=None):
            calls.append({"params": params, "options": options})
            return {"data": [{"id": "po_old_1", "object": "payout", "amount": 99, "currency": "usd", "status": "paid",
                              "arrival_date": 1790640000, "created": 1790553600, "automatic": True}]}

    class _Client:
        class v1:  # noqa: N801
            payouts = _Payouts()

    monkeypatch.setattr("routes.admin_billing_actions.stripe_client", lambda api_key=None: _Client())
    admin = _client(build_admin_router, BILLING_ADMIN, db)

    first = admin.post("/api/admin/billing/payouts/backfill", json={"account_id": ACCOUNT})
    second = admin.post("/api/admin/billing/payouts/backfill", json={"account_id": ACCOUNT})

    assert first.status_code == 200, first.text
    assert (first.json()["count"], first.json()["payouts"][0]["amount_cents"]) == (1, 99)
    assert calls[0]["options"] == {"stripe_account": ACCOUNT}
    assert second.status_code == 200 and len(db[payouts.COLLECTION].rows) == 1
    assert db[payouts.COLLECTION].rows[0]["status"] == "paid"
    assert admin.post("/api/admin/billing/payouts/backfill", json={"account_id": "acct_nobody"}).status_code == 404
    provider = _client(build_admin_router, VET, db)
    assert provider.post("/api/admin/billing/payouts/backfill", json={"account_id": ACCOUNT}).status_code == 403


def test_operator_backfill_reports_a_refused_stripe_read_and_records_nothing(monkeypatch):
    import stripe
    db = _DB()
    _seed(db)

    class _Payouts:
        def list(self, params=None, options=None):
            raise stripe.PermissionError("more_permissions_required")

    class _Client:
        class v1:  # noqa: N801
            payouts = _Payouts()

    monkeypatch.setattr("routes.admin_billing_actions.stripe_client", lambda api_key=None: _Client())
    admin = _client(build_admin_router, BILLING_ADMIN, db)

    r = admin.post("/api/admin/billing/payouts/backfill", json={"account_id": ACCOUNT})

    assert r.status_code == 502 and "Payouts read" in r.json()["detail"]
    assert db[payouts.COLLECTION].rows == []


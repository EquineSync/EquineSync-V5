"""G1 — barn-collected invoice platform fee (founder policy, 8 Sep 2026).

    0.75% of the invoice, capped at $25 per paid invoice; charged only when
    payment actually collects; refunded proportionally; per-barn override
    and waiver with effective dates and an audited history; visible before
    checkout; kept entirely separate from the provider/trainer fee schedule.

The nine tests the founder listed as required are all here (named after
the requirement), plus the effective-date, preview, config, rounding, and
authority cases the implementation needed.

Fake DB, fake Stripe client, no network -- reusing the harness from
test_barn_invoice_payments.py so the two files describe the same surface.
"""
from __future__ import annotations

import asyncio
import os
import re
import sys
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from idempotency_test_support import auto_keyed  # noqa: E402  (P01-E2 R-487-D08: one key per operation)
from privileged_session_support import proven_verdict  # noqa: E402  (P01-D: the verdict the auth layer attaches)

os.environ.setdefault("MONGO_URL", "mongodb://localhost:27017/test")
os.environ.setdefault("DB_NAME", "equinesync_test")

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))
if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from core import audit  # noqa: E402
from core import barn_platform_fee as bf  # noqa: E402
from core import provider_payments as pp  # noqa: E402
from routes import admin_billing_actions  # noqa: E402
from routes.admin_billing_actions import build_router as build_admin_router  # noqa: E402
from test_barn_invoice_payments import (  # noqa: E402
    _Collection,
    _FakeDB,
    _admin,
    _billing_client,
    _invoice,
    _onboarded_barn,
    _owner,
    _patch_stripe,
    _webhook_client,
)


# ---------------------------------------------------------------------------
# Harness additions
# ---------------------------------------------------------------------------

class _DB(_FakeDB):
    def __init__(self):
        super().__init__()
        self.billing_actions = _Collection([])


def _platform_admin(**overrides):
    row = {"id": "pa-1", "role": "admin", "barn_id": "barn-1", "email": "billing@equinesync.test",
           "platform_role": "billing_admin", "_privileged_session": proven_verdict()}
    row.update(overrides)
    return row


def _admin_client(user: Dict[str, Any], db: _DB):
    async def get_current_user():
        return dict(user)

    app = FastAPI()
    app.include_router(build_admin_router(db=db, get_current_user=get_current_user), prefix="/api")
    return auto_keyed(TestClient(app))


def _memory_audit_store(monkeypatch):
    """Keep non-router audit writes real, but confined to this test's memory."""
    store = SimpleNamespace(audit_log=_Collection([]))
    monkeypatch.setattr(audit, "db", store)
    monkeypatch.setattr(audit, "_state", deepcopy(audit._state))
    return store


@pytest.fixture(autouse=True)
def _audit_store(monkeypatch):
    return _memory_audit_store(monkeypatch)


def _capture_audit(monkeypatch) -> List[Dict[str, Any]]:
    captured: List[Dict[str, Any]] = []

    class RouterAudit:
        fault = None  # P01-E2: the fault test sets missing / duplicate / unexpected on the outcome path

        async def record(self, **kwargs):
            captured.append(kwargs)

        def required_action(self, **kwargs):
            # P01-E2 (D-08a): the platform-fee assignment is a fail-closed action now; its
            # intent and outcome go through the real contract, written to a sink that keeps
            # the outcome row in `captured` (as the old record call was) and drops the intent.
            from contextlib import asynccontextmanager

            proxy = self

            class _Sink:
                async def insert_one(self, doc):
                    if not str(doc.get("action", "")).endswith(".intent"):
                        if proxy.fault != "missing":
                            captured.append(dict(doc))
                        if proxy.fault == "duplicate":
                            captured.append(dict(doc))
                        elif proxy.fault == "unexpected":
                            captured.append({"action": "unexpected.router.action"})
                    return SimpleNamespace(acknowledged=True, inserted_id="sink")

            @asynccontextmanager
            async def _ctx():
                async with audit.required_action(**kwargs, _db=SimpleNamespace(audit_log=_Sink())) as act:
                    yield act
            return _ctx()

        def __getattr__(self, name):
            return getattr(audit, name)

    proxy = RouterAudit()
    monkeypatch.setattr(admin_billing_actions, "audit", proxy)
    # P01-E2 (R-487-01): the assignment's intent and outcome are written by the
    # durable action runner, which reaches the audit module through its own import.
    import core.admin_action_claims as action_claims
    monkeypatch.setattr(action_claims, "audit", proxy)
    return captured


def test_router_audit_capture_keeps_job_writes_separate(monkeypatch, _audit_store):
    real_record = audit.record
    captured = _capture_audit(monkeypatch)
    db = _DB()
    db.barns.rows.append(_onboarded_barn())
    client = _admin_client(_platform_admin(), db)

    async def completed_job():
        return {"stats": {"synthetic": 1}}

    for body, count in [
        ({"mode": "override", "bps": 50, "cap_cents": 1000, "reason": "test"}, 1),
        ({"mode": "override", "bps": 50, "cap_cents": 1000, "reason": "retry"}, 1),
        ({"mode": "waived", "reason": "test"}, 2),
        ({"mode": "default", "reason": "test"}, 3),
    ]:
        response = client.put("/api/admin/billing/barns/barn-1/platform-fee", json=body)
        assert response.status_code == 200, response.text
        assert len(captured) == count
        assert asyncio.run(audit.job_pass("synthetic_isolation", completed_job())) == {"stats": {"synthetic": 1}}
        assert len(captured) == count

    assert [row["action"] for row in captured] == ["admin.billing.barn_platform_fee.assign"] * 3
    assert [row["metadata"]["new_mode"] for row in captured] == ["override", "waived", "default"]
    assert [row["action"] for row in _audit_store.audit_log.rows] == ["job.synthetic_isolation"] * 4
    assert audit.record is real_record
    # P01-E2: required_action is wrapped by the proxy (the platform-fee PUT is a fail-closed
    # action now); every other audit API is still forwarded unchanged.
    for name in ("job_pass", "health", "record_required", "outcome_status", "ActionHandle"):
        assert getattr(admin_billing_actions.audit, name) is getattr(audit, name)
    # Unexpected router actions must remain visible; no action-prefix filter.
    asyncio.run(admin_billing_actions.audit.record(action="unexpected.router.action"))
    assert captured[-1] == {"action": "unexpected.router.action"}


def test_router_capture_and_memory_store_restore_on_error(monkeypatch):
    previous_proxy, previous_db, previous_state = admin_billing_actions.audit, audit.db, audit._state
    real_record = audit.record
    with pytest.raises(RuntimeError, match="synthetic teardown"):
        with monkeypatch.context() as scoped:
            store = _memory_audit_store(scoped)
            captured = _capture_audit(scoped)
            asyncio.run(audit.record(action="synthetic.global"))
            asyncio.run(admin_billing_actions.audit.record(action="synthetic.router"))
            assert [row["action"] for row in store.audit_log.rows] == ["synthetic.global"]
            assert captured == [{"action": "synthetic.router"}]
            raise RuntimeError("synthetic teardown")
    assert admin_billing_actions.audit is previous_proxy
    assert audit.db is previous_db
    assert audit._state is previous_state
    assert audit.record is real_record


@pytest.mark.parametrize("fault", ["missing", "duplicate", "unexpected"])
def test_original_router_assertions_reject_audit_faults(monkeypatch, fault):
    real_capture = _capture_audit

    def faulty_capture(patch):
        captured = real_capture(patch)
        # P01-E2: the platform-fee assignment writes its outcome through the fail-closed
        # contract, so the fault is injected on the proxy's outcome path, not on record().
        patch.setattr(admin_billing_actions.audit, "fault", fault)
        return captured

    monkeypatch.setattr(sys.modules[__name__], "_capture_audit", faulty_capture)
    with pytest.raises(AssertionError):
        test_admin_fee_changes_are_audited(monkeypatch)


def test_refund_audit_uses_memory_without_entering_router_capture(monkeypatch, _audit_store):
    real_record = audit.record
    real_capture = _capture_audit
    captures = []

    def capture(patch):
        rows = real_capture(patch)
        captures.append(rows)
        return rows

    monkeypatch.setattr(sys.modules[__name__], "_capture_audit", capture)
    test_test_mode_collection_and_refund_land_in_the_test_bucket_end_to_end(monkeypatch)
    # P01-E2: the admin reads the flow performs leave their fail-closed access rows (admin.read.access)
    # in the memory store beside the two invoice rows; they are the D-08a gate, not router capture.
    assert [row["action"] for row in _audit_store.audit_log.rows if row["action"] != "admin.read.access"] == ["invoice.checkout_created", "invoice.refunded"]
    assert captures == [[]]
    assert audit.record is real_record


def _iso(dt: datetime) -> str:
    return dt.isoformat()


def _checkout_and_collect(db, monkeypatch, total: float, invoice_id: str = "inv-1"):
    """Owner checkout followed by the webhook that confirms collection."""
    calls = _patch_stripe(monkeypatch)
    db.invoices.rows.append(_invoice(id=invoice_id, total=total))
    owner_client, _ = _billing_client(_owner(), db)
    r = owner_client.post(f"/api/invoices/{invoice_id}/checkout")
    assert r.status_code == 200, r.text
    _webhook_client(db).post("/api/webhook/stripe-barn-invoices", json={
        "id": f"evt_{invoice_id}", "type": "checkout.session.completed",
        "data": {"object": {"id": "cs_test_barn_1", "currency": "usd", "payment_status": "paid", "amount_total": _invoice_row(db, invoice_id)["amount_charged_cents"], "metadata": {"equinesync_invoice_id": invoice_id}, "payment_intent": f"pi_{invoice_id}"}},
    })
    return calls


def _invoice_row(db, invoice_id: str = "inv-1") -> Dict[str, Any]:
    return next(row for row in db.invoices.rows if row["id"] == invoice_id)


# ---------------------------------------------------------------------------
# Pure policy math
# ---------------------------------------------------------------------------

def test_default_policy_is_75_bps_capped_at_25_dollars(monkeypatch):
    monkeypatch.delenv(bf.ENV_BPS, raising=False)
    monkeypatch.delenv(bf.ENV_CAP_CENTS, raising=False)
    assert bf.default_policy() == {"mode": "default", "bps": 75, "cap_cents": 2500}


def test_calculate_rounds_half_up_and_handles_zero_cases(monkeypatch):
    monkeypatch.delenv(bf.ENV_BPS, raising=False)
    monkeypatch.delenv(bf.ENV_CAP_CENTS, raising=False)
    assert bf.calculate_barn_platform_fee(10_000) == 75           # $100 -> 75c
    assert bf.calculate_barn_platform_fee(12_345) == 93           # 92.5875 -> 93
    assert bf.calculate_barn_platform_fee(1) == 0                 # 0.0075c -> 0
    assert bf.calculate_barn_platform_fee(67) == 1                # 0.5025c -> 1 (half up)
    assert bf.calculate_barn_platform_fee(0) == 0
    assert bf.calculate_barn_platform_fee(-500) == 0
    assert bf.calculate_barn_platform_fee(10_000, bps=0, cap_cents=2500) == 0
    assert bf.calculate_barn_platform_fee(10_000, bps=50, cap_cents=None) == 50  # uncapped


def test_fee_caps_at_25_dollars(monkeypatch):
    """Required: fee caps at $25."""
    monkeypatch.delenv(bf.ENV_BPS, raising=False)
    monkeypatch.delenv(bf.ENV_CAP_CENTS, raising=False)
    assert bf.calculate_barn_platform_fee(300_000) == 2250   # $3,000 -> $22.50, under the cap
    assert bf.calculate_barn_platform_fee(333_333) == 2500   # $3,333.33 -> exactly the cap
    assert bf.calculate_barn_platform_fee(500_000) == 2500   # $5,000 -> capped
    assert bf.calculate_barn_platform_fee(5_000_000) == 2500
    preview = bf.fee_preview(500_000, {**bf.default_policy(), "source": "platform_default"})
    assert preview["fee_cents"] == 2500 and preview["capped"] is True
    assert preview["net_to_barn_cents"] == 497_500


def test_env_config_overrides_the_built_in_default(monkeypatch):
    monkeypatch.setenv(bf.ENV_BPS, "100")
    monkeypatch.setenv(bf.ENV_CAP_CENTS, "500")
    assert bf.default_policy() == {"mode": "default", "bps": 100, "cap_cents": 500}
    assert bf.calculate_barn_platform_fee(10_000) == 100
    assert bf.calculate_barn_platform_fee(100_000) == 500
    monkeypatch.setenv(bf.ENV_BPS, "not-a-number")
    assert bf.default_policy()["bps"] == 75  # garbage falls back, never raises


def test_proportional_reversal_math():
    # partial: 75c fee on $100, $40 refund -> 30c
    assert bf.proportional_fee_reversal(75, 4000, 10_000, 0, is_full=False) == 30
    # a second partial that completes the refund reverses exactly what is left
    assert bf.proportional_fee_reversal(75, 6000, 10_000, 30, is_full=True) == 45
    # full refund in one go
    assert bf.proportional_fee_reversal(75, 10_000, 10_000, 0, is_full=True) == 75
    # never more than remains, never negative, nothing when nothing was charged
    assert bf.proportional_fee_reversal(75, 9900, 10_000, 70, is_full=False) == 5
    assert bf.proportional_fee_reversal(0, 4000, 10_000, 0, is_full=False) == 0
    assert bf.proportional_fee_reversal(75, 4000, 10_000, 75, is_full=True) == 0


# ---------------------------------------------------------------------------
# Collection: the fee is charged only when payment actually collects
# ---------------------------------------------------------------------------

def test_fee_applies_to_successful_barn_collected_invoice_payment(monkeypatch):
    """FD-2026-09-28-39: 5% of $100, paid by the owner on top; collected on the webhook."""
    db = _DB()
    db.barns.rows.append(_onboarded_barn())
    calls = _checkout_and_collect(db, monkeypatch, total=100.0)

    session = [c for c in calls if c["kind"] == "checkout_session"][0]
    assert session["params"]["payment_intent_data"]["application_fee_amount"] == 500
    assert session["params"]["line_items"][0]["price_data"]["unit_amount"] == 10500
    inv = _invoice_row(db)
    assert inv["status"] == "paid"
    assert inv["platform_fee_cents"] == 500
    assert inv["platform_fee_bps"] == 500
    assert inv["platform_fee_cap_cents"] is None
    assert inv["platform_fee_policy_mode"] == "fee_inclusive_buyer_paid"
    assert inv["platform_fee_policy_source"] == "FD-2026-09-28-39"
    assert inv["platform_fee_status"] == "collected"
    assert inv["platform_fee_collected_cents"] == 500
    assert inv["platform_fee_collected_at"]
def test_fee_does_not_apply_to_unpaid_draft_voided_failed_or_test_invoices(monkeypatch):
    """Required: no fee on unpaid, draft, voided, failed, or test-mode invoices."""
    # Draft / void / credit / already-paid: checkout is refused outright,
    # so no session, no application fee, no fee fields at all.
    for status in ("draft", "void", "credit", "paid", "refunded"):
        calls = _patch_stripe(monkeypatch)
        db = _DB()
        db.barns.rows.append(_onboarded_barn())
        db.invoices.rows.append(_invoice(status=status))
        client, _ = _billing_client(_owner(), db)
        r = client.post("/api/invoices/inv-1/checkout")
        # An issuer's unissued draft is not visible to its eventual payer.
        assert r.status_code == (404 if status == "draft" else 409), (status, r.text)
        assert calls == []
        assert "platform_fee_cents" not in db.invoices.rows[0]
        assert "platform_fee_status" not in db.invoices.rows[0]

    # Unpaid: checkout created but the owner never completes it -> the fee
    # stays pending, nothing is recorded as collected.
    _patch_stripe(monkeypatch)
    db = _DB()
    db.barns.rows.append(_onboarded_barn())
    db.invoices.rows.append(_invoice(total=100.0))
    client, _ = _billing_client(_owner(), db)
    assert client.post("/api/invoices/inv-1/checkout").status_code == 200
    inv = _invoice_row(db)
    assert inv["status"] == "open"
    assert inv["platform_fee_status"] == "pending_collection"
    assert "platform_fee_collected_cents" not in inv

    # Failed / abandoned payment: Stripe never sends checkout.session.completed.
    # An expiry event must not collect anything either.
    _webhook_client(db).post("/api/webhook/stripe-barn-invoices", json={
        "id": "evt_expired", "type": "checkout.session.expired",
        "data": {"object": {"metadata": {"equinesync_invoice_id": "inv-1"}}},
    })
    inv = _invoice_row(db)
    assert inv["status"] == "open"
    assert inv["platform_fee_status"] == "pending_collection"
    assert "platform_fee_collected_cents" not in inv

    # A voided invoice never reaches collection: void it, then the webhook
    # arriving late for a session that was never paid changes nothing.
    db2 = _DB()
    db2.barns.rows.append(_onboarded_barn())
    db2.invoices.rows.append(_invoice(status="void"))
    _webhook_client(db2).post("/api/webhook/stripe-barn-invoices", json={
        "id": "evt_void", "type": "checkout.session.completed",
        "data": {"object": {"metadata": {"equinesync_invoice_id": "inv-1"}, "payment_intent": "pi_x"}},
    })
    assert "platform_fee_collected_cents" not in db2.invoices.rows[0]

    # Test-mode key: the application fee is still passed to Stripe so the
    # path is exercised end to end, but the record is flagged non-live and
    # must never count as revenue.
    db3 = _DB()
    db3.barns.rows.append(_onboarded_barn())
    _checkout_and_collect(db3, monkeypatch, total=100.0)
    assert _invoice_row(db3)["platform_fee_is_live"] is False


def test_live_collection_is_flagged_live(monkeypatch):
    calls = _patch_stripe(monkeypatch, key="rk_live_barn_proof")
    monkeypatch.setenv("STRIPE_LIVE_BARN_INVOICES_ENABLED", "true")
    db = _DB()
    db.barns.rows.append(_onboarded_barn())
    db.invoices.rows.append(_invoice(total=100.0))
    client, _ = _billing_client(_owner(), db)
    assert client.post("/api/invoices/inv-1/checkout").status_code == 200
    assert calls[0]["params"]["payment_intent_data"]["application_fee_amount"] == 500
    assert _invoice_row(db)["platform_fee_is_live"] is True
# ---------------------------------------------------------------------------
# Refunds
# ---------------------------------------------------------------------------

def test_partial_refund_reverses_proportional_fee(monkeypatch):
    """Partial refunds reverse the proportional fee, in proportion to what the
    owner actually paid ($105.00 under FD-2026-09-28-39)."""
    db = _DB()
    db.barns.rows.append(_onboarded_barn())
    calls = _checkout_and_collect(db, monkeypatch, total=100.0)

    admin_client, _ = _billing_client(_admin(), db)
    r = admin_client.post("/api/invoices/inv-1/stripe-refund", json={"amount": 42})

    assert r.status_code == 200, r.text
    refund = [c for c in calls if c["kind"] == "refund"][0]
    assert refund["params"]["amount"] == 4200
    assert refund["params"]["refund_application_fee"] is True   # Stripe returns the fee share
    assert refund["params"]["reverse_transfer"] is True
    inv = _invoice_row(db)
    assert inv["status"] == "partially_refunded"
    assert inv["platform_fee_refunded_cents"] == 200                # 42/105 of 500c
    assert inv["platform_fee_status"] == "partially_refunded"
    assert inv["refunds"][0]["platform_fee_refunded_cents"] == 200
def test_full_refund_reverses_full_fee(monkeypatch):
    """A full refund returns everything the owner paid, fee included."""
    db = _DB()
    db.barns.rows.append(_onboarded_barn())
    calls = _checkout_and_collect(db, monkeypatch, total=100.0)

    admin_client, _ = _billing_client(_admin(), db)
    r = admin_client.post("/api/invoices/inv-1/stripe-refund", json={})

    assert r.status_code == 200, r.text
    refund = [c for c in calls if c["kind"] == "refund"][0]
    assert refund["params"]["amount"] == 10500
    inv = _invoice_row(db)
    assert inv["status"] == "refunded"
    assert inv["platform_fee_refunded_cents"] == 500
    assert inv["platform_fee_status"] == "refunded"
def test_two_partial_refunds_that_add_up_reverse_exactly_the_whole_fee(monkeypatch):
    # 35/105 of 500c is 166.67 -> 167; the remainder must then be 333, not
    # another rounded share that leaves a phantom cent.
    db = _DB()
    db.barns.rows.append(_onboarded_barn())
    _checkout_and_collect(db, monkeypatch, total=100.0)
    admin_client, _ = _billing_client(_admin(), db)

    assert admin_client.post("/api/invoices/inv-1/stripe-refund", json={"amount": 35}).status_code == 200
    assert _invoice_row(db)["platform_fee_refunded_cents"] == 167
    assert admin_client.post("/api/invoices/inv-1/stripe-refund", json={"amount": 70}).status_code == 200
    inv = _invoice_row(db)
    assert inv["platform_fee_refunded_cents"] == 500
    assert inv["platform_fee_status"] == "refunded"
    assert [r["id"] for r in inv["refunds"]] == ["re_barn_1", "re_barn_2"]
    assert sum(r["amount"] for r in inv["refunds"]) == 105
def test_refund_of_a_non_connect_invoice_records_no_fee_reversal(monkeypatch):
    _patch_stripe(monkeypatch)
    db = _DB()
    db.invoices.rows.append(_invoice(status="paid", stripe_payment_intent_id="pi_direct"))
    client, _ = _billing_client(_admin(), db)
    assert client.post("/api/invoices/inv-1/stripe-refund", json={}).status_code == 200
    inv = _invoice_row(db)
    assert "platform_fee_refunded_cents" not in inv
    assert "platform_fee_status" not in inv


# ---------------------------------------------------------------------------
# Per-barn policy: override, waiver, effective dates
# ---------------------------------------------------------------------------

def test_per_barn_override_is_retired(monkeypatch):
    """FD-2026-09-28-39 retired per-barn rates and caps: one rate, 5%, no cap."""
    calls = _patch_stripe(monkeypatch)
    db = _DB()
    db.barns.rows.append(_onboarded_barn(platform_fee_policy={
        "mode": "override", "bps": 50, "cap_cents": 1000,
        "effective_from": _iso(datetime.now(timezone.utc) - timedelta(hours=1)),
        "reason": "negotiated launch account",
    }))
    db.invoices.rows.append(_invoice(id="inv-small", total=100.0))
    db.invoices.rows.append(_invoice(id="inv-large", total=5000.0))
    client, _ = _billing_client(_owner(), db)

    assert client.post("/api/invoices/inv-small/checkout").status_code == 200
    assert client.post("/api/invoices/inv-large/checkout").status_code == 200

    fees = [c["params"]["payment_intent_data"]["application_fee_amount"] for c in calls]
    assert fees == [500, 25000]           # 5% of $100 and of $5,000; no cap
    small = _invoice_row(db, "inv-small")
    assert small["platform_fee_policy_mode"] == "fee_inclusive_buyer_paid"
    assert small["platform_fee_bps"] == 500 and small["platform_fee_cap_cents"] is None
def test_waiver_is_retired(monkeypatch):
    """A stored waiver no longer changes the fee (FD-2026-09-28-39)."""
    calls = _patch_stripe(monkeypatch)
    db = _DB()
    db.barns.rows.append(_onboarded_barn(platform_fee_policy={
        "mode": "waived", "bps": 0, "cap_cents": 0,
        "effective_from": _iso(datetime.now(timezone.utc) - timedelta(days=1)),
        "reason": "pilot barn",
    }))
    db.invoices.rows.append(_invoice(total=5000.0))
    client, _ = _billing_client(_owner(), db)

    r = client.post("/api/invoices/inv-1/checkout")

    assert r.status_code == 200, r.text
    assert r.json()["platform_fee_cents"] == 25000
    assert calls[0]["params"]["payment_intent_data"]["application_fee_amount"] == 25000
    inv = _invoice_row(db)
    assert inv["platform_fee_cents"] == 25000
    assert inv["platform_fee_policy_source"] == "FD-2026-09-28-39"
def test_scheduled_policy_resolution_still_works_but_no_longer_prices_checkout(monkeypatch):
    calls = _patch_stripe(monkeypatch)
    future = _iso(datetime.now(timezone.utc) + timedelta(days=3))
    db = _DB()
    db.barns.rows.append(_onboarded_barn(platform_fee_policy={
        "mode": "waived", "bps": 0, "cap_cents": 0, "effective_from": future, "reason": "from next week",
    }))
    db.invoices.rows.append(_invoice(total=100.0))
    client, _ = _billing_client(_owner(), db)

    preview = client.get("/api/invoices/inv-1/fee-preview").json()
    assert preview["fee_cents"] == 500 and preview["mode"] == "fee_inclusive_buyer_paid"
    assert client.post("/api/invoices/inv-1/checkout").status_code == 200
    assert calls[0]["params"]["payment_intent_data"]["application_fee_amount"] == 500

    # The policy resolver is kept for history; it is not consulted at checkout.
    resolved = bf.resolve_barn_fee_policy(db.barns.rows[0])
    assert resolved["mode"] == "default" and resolved["pending"]["mode"] == "waived"
def test_resolve_handles_missing_and_malformed_policy(monkeypatch):
    monkeypatch.delenv(bf.ENV_BPS, raising=False)
    monkeypatch.delenv(bf.ENV_CAP_CENTS, raising=False)
    assert bf.resolve_barn_fee_policy(None)["bps"] == 75
    assert bf.resolve_barn_fee_policy({})["source"] == "platform_default"
    assert bf.resolve_barn_fee_policy({"platform_fee_policy": {"mode": "nonsense"}})["bps"] == 75
    # An override with a garbage effective_from is treated as in force now
    # (the assignment path validates the timestamp; a hand-edited row
    # should fail toward the stored intent, not silently default).
    resolved = bf.resolve_barn_fee_policy({"platform_fee_policy": {"mode": "override", "bps": 10, "effective_from": "??"}})
    assert resolved["mode"] == "override" and resolved["bps"] == 10 and resolved["cap_cents"] == 2500


# ---------------------------------------------------------------------------
# Fee preview before checkout
# ---------------------------------------------------------------------------

def test_fee_preview_is_visible_to_the_owner_and_barn_staff_only(monkeypatch):
    _patch_stripe(monkeypatch)
    db = _DB()
    db.barns.rows.append(_onboarded_barn())
    db.invoices.rows.append(_invoice(total=123.45))

    owner_client, _ = _billing_client(_owner(), db)
    preview = owner_client.get("/api/invoices/inv-1/fee-preview")
    assert preview.status_code == 200, preview.text
    body = preview.json()
    # FD-2026-09-28-39: the barn receives its total; the owner pays total plus fee.
    assert body["amount_cents"] == 12345 and body["fee_cents"] == 618
    assert body["net_to_barn_cents"] == 12345 and body["buyer_price_cents"] == 12963
    assert body["ach_discount_cents"] == 259 and body["ach_price_cents"] == 12704
    assert body["bps"] == 500 and body["cap_cents"] is None and body["capped"] is False
    assert body["min_fee_cents"] == 200
    assert body["collectable"] is True and body["platform_fee_status"] is None

    for role in ("barn_owner", "barn_manager", "trainer", "admin"):
        staff_client, _ = _billing_client(_admin(role=role), db)
        assert staff_client.get("/api/invoices/inv-1/fee-preview").status_code == 200, role

    other_owner, _ = _billing_client(_owner(id="owner-2"), db)
    assert other_owner.get("/api/invoices/inv-1/fee-preview").status_code == 404
    groom, _ = _billing_client(_admin(id="groom-1", role="groom"), db)
    assert groom.get("/api/invoices/inv-1/fee-preview").status_code == 404
def test_fee_preview_reports_not_collectable_before_onboarding(monkeypatch):
    _patch_stripe(monkeypatch)
    db = _DB()
    db.barns.rows.append({"id": "barn-1", "name": "Willow Creek"})
    db.invoices.rows.append(_invoice(total=100.0))
    client, _ = _billing_client(_owner(), db)
    body = client.get("/api/invoices/inv-1/fee-preview").json()
    assert body["fee_cents"] == 500 and body["collectable"] is False
# ---------------------------------------------------------------------------
# Admin controls
# ---------------------------------------------------------------------------

def test_admin_fee_changes_are_audited(monkeypatch):
    """Required: admin fee changes are audited (ledger + audit trail + history)."""
    captured = _capture_audit(monkeypatch)
    db = _DB()
    db.barns.rows.append(_onboarded_barn())
    client = _admin_client(_platform_admin(), db)

    r = client.put("/api/admin/billing/barns/barn-1/platform-fee",
                   json={"mode": "override", "bps": 50, "cap_cents": 1000, "reason": "negotiated launch account"})

    assert r.status_code == 200, r.text
    body = r.json()
    assert body["ok"] is True and "noop" not in body
    assert body["previous"]["effective"]["mode"] == "default"
    assert body["current"]["effective"] == {
        **body["current"]["effective"], "mode": "override", "bps": 50, "cap_cents": 1000, "source": "barn_override",
    }
    stored = db.barns.rows[0]["platform_fee_policy"]
    assert stored["mode"] == "override" and stored["bps"] == 50 and stored["cap_cents"] == 1000
    assert stored["reason"] == "negotiated launch account"
    assert stored["set_by"] == "pa-1" and stored["effective_from"]
    history = db.barns.rows[0]["platform_fee_policy_history"]
    assert len(history) == 1 and history[0]["previous"] is None and history[0]["new"]["bps"] == 50

    ledger = db.billing_actions.rows
    assert len(ledger) == 1
    assert ledger[0]["action"] == "barn_platform_fee.assign"
    assert ledger[0]["barn_id"] == "barn-1"
    assert ledger[0]["previous_policy"] is None and ledger[0]["new_policy"]["bps"] == 50
    assert ledger[0]["effective_bps"] == 50 and ledger[0]["effective_cap_cents"] == 1000
    assert ledger[0]["performed_by"] == "pa-1" and ledger[0]["performed_by_platform_role"] == "billing_admin"

    assert [c["action"] for c in captured] == ["admin.billing.barn_platform_fee.assign"]
    assert captured[0]["resource_type"] == "barn_platform_fee" and captured[0]["resource_id"] == "barn-1"
    assert captured[0]["metadata"]["new_bps"] == 50 and captured[0]["metadata"]["reason"] == "negotiated launch account"

    # Re-assigning identical terms is a recorded no-op: no second ledger row.
    again = client.put("/api/admin/billing/barns/barn-1/platform-fee",
                       json={"mode": "override", "bps": 50, "cap_cents": 1000, "reason": "same"})
    assert again.status_code == 200 and again.json()["noop"] is True
    assert len(db.billing_actions.rows) == 1 and len(db.barns.rows[0]["platform_fee_policy_history"]) == 1

    # Waiving afterwards is a second audited change with the override as "previous".
    waive = client.put("/api/admin/billing/barns/barn-1/platform-fee", json={"mode": "waived", "reason": "pilot"})
    assert waive.status_code == 200, waive.text
    assert db.barns.rows[0]["platform_fee_policy"]["mode"] == "waived"
    assert db.billing_actions.rows[1]["previous_policy"]["bps"] == 50
    assert db.billing_actions.rows[1]["effective_bps"] == 0
    assert len(db.barns.rows[0]["platform_fee_policy_history"]) == 2
    assert len(captured) == 2

    # Back to default clears the override; still audited.
    back = client.put("/api/admin/billing/barns/barn-1/platform-fee", json={"mode": "default", "reason": "pilot ended"})
    assert back.status_code == 200
    assert back.json()["current"]["effective"]["bps"] == 75
    assert len(db.billing_actions.rows) == 3


def test_admin_scheduled_change_is_recorded_as_pending(monkeypatch):
    _capture_audit(monkeypatch)
    db = _DB()
    db.barns.rows.append(_onboarded_barn())
    client = _admin_client(_platform_admin(), db)
    future = _iso(datetime.now(timezone.utc) + timedelta(days=7))

    r = client.put("/api/admin/billing/barns/barn-1/platform-fee",
                   json={"mode": "waived", "effective_from": future, "reason": "waiver starts next week"})

    assert r.status_code == 200, r.text
    current = r.json()["current"]["effective"]
    assert current["mode"] == "default" and current["bps"] == 75
    assert current["pending"]["mode"] == "waived"
    assert db.billing_actions.rows[0]["scheduled"] is True
    view = client.get("/api/admin/billing/barns/barn-1/platform-fee").json()
    assert view["stored"]["mode"] == "waived" and view["effective"]["pending"]["effective_from"] == current["pending"]["effective_from"]


def test_admin_assignment_validation(monkeypatch):
    _capture_audit(monkeypatch)
    db = _DB()
    db.barns.rows.append(_onboarded_barn())
    client = _admin_client(_platform_admin(), db)
    bad = [
        {"mode": "override", "reason": "no bps"},                              # override needs bps
        {"mode": "override", "bps": 250, "reason": "too high"},                # above the ceiling
        {"mode": "waived", "bps": 10, "reason": "bps on a waiver"},            # bps only with override
        {"mode": "default", "cap_cents": 100, "reason": "cap on default"},     # cap only with override
        {"mode": "custom", "reason": "unknown mode"},
        {"mode": "waived", "effective_from": "next tuesday", "reason": "bad date"},
    ]
    for body in bad:
        r = client.put("/api/admin/billing/barns/barn-1/platform-fee", json=body)
        assert r.status_code == 422, (body, r.text)
    assert db.billing_actions.rows == []
    assert "platform_fee_policy" not in db.barns.rows[0]

    assert client.put("/api/admin/billing/barns/nope/platform-fee",
                      json={"mode": "waived", "reason": "x"}).status_code == 404
    assert client.get("/api/admin/billing/barns/nope/platform-fee").status_code == 404


def test_admin_fee_controls_require_platform_billing_authority(monkeypatch):
    _capture_audit(monkeypatch)
    db = _DB()
    db.barns.rows.append(_onboarded_barn())
    for user in (_admin(), _admin(platform_role="support_admin"), _admin(platform_role="read_only_auditor")):
        client = _admin_client(user, db)
        assert client.get("/api/admin/billing/barn-platform-fee").status_code == 403
        assert client.get("/api/admin/billing/barns/barn-1/platform-fee").status_code == 403
        r = client.put("/api/admin/billing/barns/barn-1/platform-fee", json={"mode": "waived", "reason": "x"})
        assert r.status_code == 403, r.text
    assert db.billing_actions.rows == [] and "platform_fee_policy" not in db.barns.rows[0]


def test_revenue_report_counts_live_fees_only_and_reports_test_mode_separately(monkeypatch):
    """Required (8 Sep expanded launch scope, item 4): test-mode fees mirror
    production but are flagged non-live and excluded from revenue reporting."""
    _capture_audit(monkeypatch)
    db = _DB()
    db.invoices.rows.extend([
        # live: collected 75, partial refund returned 30 -> net 45
        {"id": "l1", "barn_id": "barn-1", "platform_fee_status": "partially_refunded",
         "platform_fee_is_live": True, "platform_fee_collected_cents": 75, "platform_fee_refunded_cents": 30},
        # live: collected 2500 (capped), untouched
        {"id": "l2", "barn_id": "barn-1", "platform_fee_status": "collected",
         "platform_fee_is_live": True, "platform_fee_collected_cents": 2500},
        # live: fully refunded -> net 0
        {"id": "l3", "barn_id": "barn-2", "platform_fee_status": "refunded",
         "platform_fee_is_live": True, "platform_fee_collected_cents": 75, "platform_fee_refunded_cents": 75},
        # test mode: collected 75 -> reported, never revenue
        {"id": "t1", "barn_id": "barn-1", "platform_fee_status": "collected",
         "platform_fee_is_live": False, "platform_fee_collected_cents": 75},
        # pending: checkout created, never paid -> not in any bucket
        {"id": "p1", "barn_id": "barn-1", "platform_fee_status": "pending_collection",
         "platform_fee_is_live": True, "platform_fee_cents": 75},
        # waived barn: collected with a zero fee -> counted, contributes 0
        {"id": "w1", "barn_id": "barn-3", "platform_fee_status": "collected",
         "platform_fee_is_live": True, "platform_fee_collected_cents": 0},
        # legacy row with no fee fields at all -> ignored
        {"id": "old", "barn_id": "barn-1", "status": "paid"},
    ])
    client = _admin_client(_platform_admin(), db)

    body = client.get("/api/admin/billing/barn-platform-fee/revenue").json()

    assert body["revenue_cents"] == 45 + 2500 + 0 + 0
    assert body["live"] == {"invoices": 4, "collected_cents": 2650, "refunded_cents": 105, "net_cents": 2545}
    assert body["test_mode"] == {"invoices": 1, "collected_cents": 75, "refunded_cents": 0, "net_cents": 75}
    assert body["excluded_test_mode_cents"] == 75
    assert body["revenue_cents"] == body["live"]["net_cents"]   # test mode never leaks in

    scoped = client.get("/api/admin/billing/barn-platform-fee/revenue?barn_id=barn-1").json()
    assert scoped["barn_id"] == "barn-1"
    assert scoped["live"] == {"invoices": 2, "collected_cents": 2575, "refunded_cents": 30, "net_cents": 2545}
    assert scoped["test_mode"]["invoices"] == 1

    for user in (_admin(), _admin(platform_role="support_admin")):
        assert _admin_client(user, db).get("/api/admin/billing/barn-platform-fee/revenue").status_code == 403


def test_test_mode_collection_and_refund_land_in_the_test_bucket_end_to_end(monkeypatch):
    """The whole path in test mode -- checkout, webhook, partial refund --
    mirrors production and then shows up as excluded revenue."""
    _capture_audit(monkeypatch)
    db = _DB()
    db.barns.rows.append(_onboarded_barn())
    _checkout_and_collect(db, monkeypatch, total=100.0)          # sk_test key -> non-live
    admin_client, _ = _billing_client(_admin(), db)
    assert admin_client.post("/api/invoices/inv-1/stripe-refund", json={"amount": 42}).status_code == 200

    body = _admin_client(_platform_admin(), db).get("/api/admin/billing/barn-platform-fee/revenue").json()
    assert body["revenue_cents"] == 0
    assert body["live"]["invoices"] == 0
    assert body["test_mode"] == {"invoices": 1, "collected_cents": 500, "refunded_cents": 200, "net_cents": 300}
def test_admin_defaults_endpoint_shows_policy_and_dollar_previews(monkeypatch):
    monkeypatch.delenv(bf.ENV_BPS, raising=False)
    monkeypatch.delenv(bf.ENV_CAP_CENTS, raising=False)
    client = _admin_client(_platform_admin(), _DB())
    body = client.get("/api/admin/billing/barn-platform-fee").json()
    assert body["default"] == {"mode": "default", "bps": 75, "cap_cents": 2500, "source": "platform_default"}
    assert body["max_override_bps"] == 200
    assert [p["fee_cents"] for p in body["preview"]] == [75, 375, 1500, 2500]
    assert body["preview"][-1]["capped"] is True


# ---------------------------------------------------------------------------
# Separation from the provider schedule
# ---------------------------------------------------------------------------

def test_provider_fee_schedule_does_not_affect_barn_collected_invoice_fees(monkeypatch):
    """The retired provider tier schedule has no effect on barn fees, and the
    barn checkout prices from the shared FD-2026-09-28-39 schedule."""
    calls = _patch_stripe(monkeypatch)
    monkeypatch.setattr(pp, "TIER_BPS", {k: 900 for k in pp.TIER_BPS})
    monkeypatch.setattr(pp, "MAX_FEE_CENTS", 1)
    monkeypatch.setenv("PROVIDER_PLATFORM_FEE_BPS", "900")
    db = _DB()
    db.barns.rows.append(_onboarded_barn())
    db.invoices.rows.append(_invoice(total=100.0))
    client, _ = _billing_client(_owner(), db)

    assert client.post("/api/invoices/inv-1/checkout").status_code == 200
    assert calls[0]["params"]["payment_intent_data"]["application_fee_amount"] == 500

    barn_src = (BACKEND / "core" / "barn_platform_fee.py").read_text(encoding="utf-8")
    assert re.search(r"^\s*(from\s+core\.provider_payments\s+import|import\s+core\.provider_payments"
                     r"|from\s+core\s+import\s+.*provider_payments)", barn_src, re.M) is None
    billing_src = (BACKEND / "routes" / "billing.py").read_text(encoding="utf-8")
    checkout = billing_src[billing_src.index('@router.post("/invoices/{invoice_id}/checkout")'):
                           billing_src.index("# ---------------- Refund / void / credit")]
    assert "platform_fee_cents(" not in checkout          # the provider function
    assert 'pricing = financial["quote"]' in checkout  # same exact-cents quote as list/detail
    projection_src = (BACKEND / "core" / "billing_projection.py").read_text(encoding="utf-8")
    assert "psf.pricing(psf.SURFACE_BARN_INVOICES" in projection_src  # shared schedule, barn surface
    assert not re.search(r"BARN_INVOICE_PLATFORM_FEE_BPS", billing_src)  # old knob is gone

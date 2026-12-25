"""G1 dunning engine — the staged nonpayment policy (core/dunning.py).

Covers the pure stage-computation logic, the async state-sync function
(fake DB + fake Stripe client, no live infra), the tenancy access-restriction
gate's horse-owner carve-out, the admin tick endpoint, and the subscription
email dispatcher's new dunning_* event keys.
"""
from __future__ import annotations

import asyncio
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from privileged_session_support import proven_verdict  # noqa: E402  (P01-D: the verdict the auth layer attaches)

os.environ.setdefault("MONGO_URL", "mongodb://localhost:27017/test")
os.environ.setdefault("DB_NAME", "equinesync_test")

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from core import dunning  # noqa: E402
from core.tenancy import make_require_active_facility  # noqa: E402
from routes.admin_billing_actions import build_router as build_admin_actions_router  # noqa: E402
from services import subscription_email_dispatcher as dispatcher  # noqa: E402


# ---------------------------------------------------------------------------
# Fake DB primitives (mirrors tests/test_refund_void_credit_authority.py)
# ---------------------------------------------------------------------------

def _value(doc: Dict[str, Any], key: str) -> Any:
    actual: Any = doc
    for part in key.split("."):
        if not isinstance(actual, dict):
            return None
        actual = actual.get(part)
    return actual


_OPERATOR_KEYS = {"$in", "$nin", "$exists", "$ne"}


def _matches(doc: Dict[str, Any], query: Dict[str, Any]) -> bool:
    for key, expected in (query or {}).items():
        if key == "$or":
            if not any(_matches(doc, clause) for clause in expected):
                return False
            continue
        actual = _value(doc, key)
        if isinstance(expected, dict) and set(expected) & _OPERATOR_KEYS:
            # Evaluate every operator present, not just the first one
            # matched — a query can combine $exists and $ne on one field.
            if "$in" in expected and actual not in expected["$in"]:
                return False
            if "$nin" in expected and actual in expected["$nin"]:
                return False
            if "$exists" in expected:
                present = key in doc and doc[key] is not None
                if present != expected["$exists"]:
                    return False
            if "$ne" in expected and actual == expected["$ne"]:
                return False
        elif actual != expected:
            return False
    return True


def _project(doc: Dict[str, Any], projection: Dict[str, Any] | None) -> Dict[str, Any]:
    if not projection or projection == {"_id": 0}:
        return {k: v for k, v in doc.items() if k != "_id"}
    included = {k for k, v in projection.items() if v and k != "_id"}
    out = {k: doc.get(k) for k in included if k in doc}
    if projection.get("_id", 1) and "_id" in doc:   # as MongoDB: _id comes with an inclusion unless it is excluded
        out["_id"] = doc["_id"]
    return out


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

    async def count_documents(self, query=None):
        return sum(1 for row in self.rows if _matches(row, query or {}))

    async def insert_one(self, doc):
        self.rows.append(dict(doc))

    async def update_one(self, query, update, upsert=False):
        for row in self.rows:
            if _matches(row, query or {}):
                for key, value in (update or {}).get("$set", {}).items():
                    row[key] = value
                for key, value in (update or {}).get("$addToSet", {}).items():
                    row.setdefault(key, [])
                    if value not in row[key]:
                        row[key].append(value)
                for key, value in (update or {}).get("$pull", {}).items():
                    if key in row and isinstance(row[key], list):
                        row[key] = [item for item in row[key] if item != value]
                return type("UpdateResult", (), {"matched_count": 1})()
        if upsert:
            doc = dict(query or {})
            doc.update((update or {}).get("$set", {}))
            self.rows.append(doc)
        return type("UpdateResult", (), {"matched_count": 0})()

    async def find_one_and_update(self, query, update, upsert=False, return_document=True):
        for row in self.rows:
            if _matches(row, query or {}):
                for key, value in (update or {}).get("$set", {}).items():
                    row[key] = value
                for key, value in (update or {}).get("$inc", {}).items():
                    row[key] = row.get(key, 0) + value
                return dict(row)
        if upsert:
            doc = dict(query or {})
            doc.update((update or {}).get("$setOnInsert", {}))
            doc.update((update or {}).get("$set", {}))
            for key, value in (update or {}).get("$inc", {}).items():
                doc[key] = doc.get(key, 0) + value
            self.rows.append(doc)
            return dict(doc)
        return None


class _FakeDB:
    def __init__(self):
        self.subscriptions = _Collection([])
        self.barns = _Collection([])
        self.payments = _Collection([])
        self.billing_actions = _Collection([])
        self.subscription_invoices = _Collection([])
        self.subscription_email_log = _Collection([])
        # The barn owner who bought the plan (#960: a buyer with no user row counts as a personal plan).
        self.users = _Collection([{"id": "owner-1", "role": "barn_owner", "barn_id": "barn-dunning-1"}])
        self.account_memberships = _Collection([])

    def __getitem__(self, name):
        return getattr(self, name)


class _FakeStripeObj(dict):
    def to_dict(self):
        return dict(self)


class _FakeStripeClient:
    def __init__(self, calls):
        self.calls = calls
        self.v1 = self
        self.invoice_items = type("InvoiceItems", (), {"create": self._create, "list": self._list})()

    def _create(self, params, options=None):
        self.calls.append({"kind": "invoice_item", "params": params})
        return _FakeStripeObj({"id": "ii_test_1", "amount": params.get("amount")})

    def _list(self, params):
        """The customer's invoice items: the ones this stand-in was asked to make (the fee is looked for before one
        is made, #960 finding 5)."""
        made = [_FakeStripeObj({"id": "ii_test_1", "metadata": call["params"].get("metadata") or {}})
                for call in self.calls if call.get("kind") == "invoice_item"
                and call["params"].get("customer") == params.get("customer")]
        return type("Listing", (), {"auto_paging_iter": lambda self: iter(made)})()


def _sub_row(**overrides):
    row = {
        "stripe_subscription_id": "sub_dunning_1",
        "stripe_customer_id": "cus_dunning_1",
        "barn_id": "barn-dunning-1",
        "status": "past_due",
        "owner_user_id": "owner-1",
    }
    row.update(overrides)
    return row


# ---------------------------------------------------------------------------
# Pure stage logic
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("days,expected", [
    (None, dunning.STAGE_NONE),
    (-1, dunning.STAGE_NONE),
    (0, dunning.STAGE_WARNING),
    (30, dunning.STAGE_WARNING),
    (31, dunning.STAGE_FINAL_NOTICE),
    (44, dunning.STAGE_FINAL_NOTICE),
    (45, dunning.STAGE_SUSPENDED),
    (59, dunning.STAGE_SUSPENDED),
    (60, dunning.STAGE_RESTRICTED),
    (200, dunning.STAGE_RESTRICTED),
])
def test_dunning_stage_for_days_past_due(days, expected):
    assert dunning.dunning_stage_for_days_past_due(days) == expected


@pytest.mark.parametrize("stage,role,expected", [
    (dunning.STAGE_NONE, "barn_manager", False),
    (dunning.STAGE_WARNING, "barn_manager", False),
    (dunning.STAGE_FINAL_NOTICE, "trainer", False),
    (dunning.STAGE_SUSPENDED, "admin", False),
    (dunning.STAGE_RESTRICTED, "barn_manager", True),
    (dunning.STAGE_RESTRICTED, "trainer", True),
    (dunning.STAGE_RESTRICTED, "admin", True),
    (dunning.STAGE_RESTRICTED, "horse_owner", False),
    (dunning.STAGE_RESTRICTED, "HORSE_OWNER", False),
    (dunning.STAGE_RESTRICTED, None, True),
])
def test_is_dunning_access_blocked(stage, role, expected):
    assert dunning.is_dunning_access_blocked(stage, role) is expected


# ---------------------------------------------------------------------------
# sync_dunning_state — async, fake DB + fake Stripe client
# ---------------------------------------------------------------------------

def test_first_past_due_starts_clock_at_warning(monkeypatch):
    calls: List[Dict[str, Any]] = []
    monkeypatch.setattr("core.dunning.stripe_client", lambda api_key=None: _FakeStripeClient(calls))
    monkeypatch.delenv("STRIPE_API_KEY", raising=False)
    db = _FakeDB()
    db.subscriptions.rows.append(_sub_row())
    db.barns.rows.append({"id": "barn-dunning-1", "status": "active"})
    now = datetime(2026, 1, 1, tzinfo=timezone.utc)

    async def _run():
        return await dunning.sync_dunning_state(db, subscription_id="sub_dunning_1", status="past_due", now=now)

    result = asyncio.run(_run())

    assert result == {"changed": True, "old_stage": dunning.STAGE_NONE, "new_stage": dunning.STAGE_WARNING}
    sub = db.subscriptions.rows[0]
    assert sub["dunning_stage"] == dunning.STAGE_WARNING
    assert sub["dunning_started_at"] == now.isoformat()
    assert "dunning_warning" in sub.get("pending_emails", [])
    assert db.barns.rows[0].get("dunning_restricted") is False
    assert calls == []  # no fee at warning stage


def test_stage_advances_with_elapsed_time_and_fee_assessed_once(monkeypatch):
    calls: List[Dict[str, Any]] = []
    monkeypatch.setattr("core.dunning.stripe_client", lambda api_key=None: _FakeStripeClient(calls))
    monkeypatch.setenv("STRIPE_API_KEY", "sk_test_dunning_proof")
    db = _FakeDB()
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    db.subscriptions.rows.append(_sub_row(dunning_stage=dunning.STAGE_WARNING, dunning_started_at=start.isoformat()))
    db.barns.rows.append({"id": "barn-dunning-1", "status": "active"})

    async def _run():
        # Day 31 -> final_notice
        r1 = await dunning.sync_dunning_state(db, subscription_id="sub_dunning_1", status="past_due",
                                              now=start + timedelta(days=31))
        assert r1["new_stage"] == dunning.STAGE_FINAL_NOTICE
        assert calls == []

        # Day 45 -> suspended, fee assessed exactly once
        r2 = await dunning.sync_dunning_state(db, subscription_id="sub_dunning_1", status="past_due",
                                              now=start + timedelta(days=45))
        assert r2["new_stage"] == dunning.STAGE_SUSPENDED
        assert len(calls) == 1
        assert calls[0]["params"]["amount"] == dunning.REINSTATEMENT_FEE_CENTS
        assert calls[0]["params"]["customer"] == "cus_dunning_1"
        sub = db.subscriptions.rows[0]
        assert sub["dunning_fee_cents"] == dunning.REINSTATEMENT_FEE_CENTS
        assert sub["dunning_fee_invoice_item_id"] == "ii_test_1"
        assert db.barns.rows[0].get("dunning_restricted") is False  # not yet restricted

        # Re-running at the same elapsed time is a no-op, no second fee.
        r2b = await dunning.sync_dunning_state(db, subscription_id="sub_dunning_1", status="past_due",
                                               now=start + timedelta(days=45))
        assert r2b["changed"] is False
        assert len(calls) == 1

        # Day 60 -> restricted, barn flips
        r3 = await dunning.sync_dunning_state(db, subscription_id="sub_dunning_1", status="past_due",
                                              now=start + timedelta(days=60))
        assert r3["new_stage"] == dunning.STAGE_RESTRICTED
        assert db.barns.rows[0].get("dunning_restricted") is True
        assert "dunning_restricted" in db.subscriptions.rows[0].get("pending_emails", [])

    asyncio.run(_run())


def test_payment_recovery_resets_everything(monkeypatch):
    monkeypatch.delenv("STRIPE_API_KEY", raising=False)
    db = _FakeDB()
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    db.subscriptions.rows.append(_sub_row(
        dunning_stage=dunning.STAGE_RESTRICTED, dunning_started_at=start.isoformat(),
        dunning_fee_cents=dunning.REINSTATEMENT_FEE_CENTS,
    ))
    db.barns.rows.append({"id": "barn-dunning-1", "status": "active", "dunning_restricted": True})

    async def _run():
        return await dunning.sync_dunning_state(db, subscription_id="sub_dunning_1", status="active",
                                                 now=start + timedelta(days=65))

    result = asyncio.run(_run())

    assert result == {"changed": True, "old_stage": dunning.STAGE_RESTRICTED, "new_stage": dunning.STAGE_NONE}
    sub = db.subscriptions.rows[0]
    assert sub["dunning_stage"] == dunning.STAGE_NONE
    assert sub["dunning_started_at"] is None
    assert "dunning_restored" in sub.get("pending_emails", [])
    assert db.barns.rows[0]["dunning_restricted"] is False


def test_recovery_is_noop_when_never_in_dunning():
    db = _FakeDB()
    db.subscriptions.rows.append(_sub_row(status="active", dunning_stage=None))

    async def _run():
        return await dunning.sync_dunning_state(db, subscription_id="sub_dunning_1", status="active")

    result = asyncio.run(_run())
    assert result["changed"] is False


def test_unrelated_status_does_not_start_or_advance_dunning():
    db = _FakeDB()
    db.subscriptions.rows.append(_sub_row(status="canceled", dunning_stage=None))

    async def _run():
        return await dunning.sync_dunning_state(db, subscription_id="sub_dunning_1", status="canceled")

    result = asyncio.run(_run())
    assert result["changed"] is False
    assert db.subscriptions.rows[0].get("dunning_stage") is None


def test_missing_subscription_is_a_safe_noop():
    db = _FakeDB()

    async def _run():
        return await dunning.sync_dunning_state(db, subscription_id="sub_missing", status="past_due")

    result = asyncio.run(_run())
    assert result == {"changed": False, "old_stage": dunning.STAGE_NONE, "new_stage": dunning.STAGE_NONE}


def test_live_key_without_flag_skips_real_fee_call_but_keeps_local_fee(monkeypatch):
    calls: List[Dict[str, Any]] = []
    monkeypatch.setattr("core.dunning.stripe_client", lambda api_key=None: _FakeStripeClient(calls))
    monkeypatch.setenv("STRIPE_API_KEY", "sk_live_dunning_proof")
    monkeypatch.delenv("STRIPE_LIVE_DUNNING_ENABLED", raising=False)
    db = _FakeDB()
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    db.subscriptions.rows.append(_sub_row(dunning_stage=dunning.STAGE_FINAL_NOTICE, dunning_started_at=start.isoformat()))
    db.barns.rows.append({"id": "barn-dunning-1", "status": "active"})

    async def _run():
        return await dunning.sync_dunning_state(db, subscription_id="sub_dunning_1", status="past_due",
                                                 now=start + timedelta(days=45))

    result = asyncio.run(_run())

    assert result["new_stage"] == dunning.STAGE_SUSPENDED
    assert calls == []  # no live Stripe call without founder approval
    assert db.subscriptions.rows[0]["dunning_fee_cents"] == dunning.REINSTATEMENT_FEE_CENTS
    assert "dunning_fee_invoice_item_id" not in db.subscriptions.rows[0]


# ---------------------------------------------------------------------------
# core/tenancy.py — access-restriction carve-out
# ---------------------------------------------------------------------------

def _tenancy_client(user: Dict[str, Any], barn_row: Dict[str, Any]):
    db = _FakeDB()
    db.barns.rows.append(barn_row)

    async def get_current_user():
        return dict(user)

    gate = make_require_active_facility(db, get_current_user)
    app = FastAPI()

    @app.get("/api/probe")
    async def probe(_user=Depends(gate)):
        return {"ok": True}

    return TestClient(app)


def test_restricted_barn_blocks_staff_role():
    client = _tenancy_client(
        {"id": "u1", "role": "barn_manager", "barn_id": "barn-1"},
        {"id": "barn-1", "status": "active", "dunning_restricted": True},
    )
    r = client.get("/api/probe")
    assert r.status_code == 403
    assert "restricted" in r.json()["detail"].lower()


def test_restricted_barn_never_blocks_horse_owner():
    client = _tenancy_client(
        {"id": "u2", "role": "horse_owner", "barn_id": "barn-1"},
        {"id": "barn-1", "status": "active", "dunning_restricted": True},
    )
    r = client.get("/api/probe")
    assert r.status_code == 200


def test_non_restricted_barn_unaffected():
    client = _tenancy_client(
        {"id": "u3", "role": "barn_manager", "barn_id": "barn-1"},
        {"id": "barn-1", "status": "active"},
    )
    r = client.get("/api/probe")
    assert r.status_code == 200


def test_disabled_still_blocks_horse_owner_too():
    """The pre-existing moderation `status=disabled` gate is a different
    concern from dunning and must NOT gain the horse_owner carve-out."""
    client = _tenancy_client(
        {"id": "u4", "role": "horse_owner", "barn_id": "barn-1"},
        {"id": "barn-1", "status": "disabled"},
    )
    r = client.get("/api/probe")
    assert r.status_code == 403
    assert r.json()["detail"] == "Facility unavailable"


def test_platform_role_bypasses_dunning_restriction():
    client = _tenancy_client(
        {"id": "u5", "role": "barn_manager", "barn_id": "barn-1", "platform_role": "billing_admin", "_privileged_session": proven_verdict()},
        {"id": "barn-1", "status": "active", "dunning_restricted": True},
    )
    r = client.get("/api/probe")
    assert r.status_code == 200


# ---------------------------------------------------------------------------
# Admin tick endpoint
# ---------------------------------------------------------------------------

def _admin_actions_client(user: Dict[str, Any], db: _FakeDB):
    async def get_current_user():
        return dict(user)

    app = FastAPI()
    app.include_router(build_admin_actions_router(db=db, get_current_user=get_current_user), prefix="/api")
    return TestClient(app)


def test_dunning_tick_requires_platform_billing_authority():
    db = _FakeDB()
    client = _admin_actions_client({"id": "u", "role": "admin"}, db)
    r = client.post("/api/admin/billing/dunning/tick")
    assert r.status_code == 403


def test_dunning_tick_advances_past_due_subscriptions(monkeypatch):
    monkeypatch.delenv("STRIPE_API_KEY", raising=False)
    db = _FakeDB()
    long_ago = (datetime.now(timezone.utc) - timedelta(days=61)).isoformat()
    db.subscriptions.rows.append(_sub_row(
        dunning_stage=dunning.STAGE_SUSPENDED, dunning_started_at=long_ago,
        dunning_fee_cents=dunning.REINSTATEMENT_FEE_CENTS,
    ))
    db.barns.rows.append({"id": "barn-dunning-1", "status": "active"})
    client = _admin_actions_client({"id": "u", "platform_role": "billing_admin", "_privileged_session": proven_verdict()}, db)

    r = client.post("/api/admin/billing/dunning/tick")

    assert r.status_code == 200, r.text
    body = r.json()
    assert body["stats"]["scanned"] == 1
    assert body["stats"]["advanced"] == 1
    assert body["transitions"][0]["new_stage"] == dunning.STAGE_RESTRICTED
    assert db.barns.rows[0]["dunning_restricted"] is True


def test_dunning_tick_scans_zero_when_nothing_delinquent():
    db = _FakeDB()
    db.subscriptions.rows.append(_sub_row(status="active", dunning_stage=None))
    client = _admin_actions_client({"id": "u", "platform_role": "super_admin", "_privileged_session": proven_verdict()}, db)

    r = client.post("/api/admin/billing/dunning/tick")

    assert r.status_code == 200, r.text
    assert r.json()["stats"] == {"scanned": 0, "advanced": 0}


# ---------------------------------------------------------------------------
# run_dunning_tick (second slice) — the pure pass, called directly rather
# than via the endpoint. Both routes/admin_billing_actions.py's manual
# endpoint (asserted above, now a thin wrapper) and core/lifespan.py's
# automatic loop call this exact function.
# ---------------------------------------------------------------------------

def test_run_dunning_tick_matches_endpoint_shape(monkeypatch):
    monkeypatch.delenv("STRIPE_API_KEY", raising=False)
    db = _FakeDB()
    long_ago = (datetime.now(timezone.utc) - timedelta(days=61)).isoformat()
    db.subscriptions.rows.append(_sub_row(
        dunning_stage=dunning.STAGE_SUSPENDED, dunning_started_at=long_ago,
        dunning_fee_cents=dunning.REINSTATEMENT_FEE_CENTS,
    ))
    db.barns.rows.append({"id": "barn-dunning-1", "status": "active"})

    def _run():
        return asyncio.run(dunning.run_dunning_tick(db))

    result = _run()
    assert result["stats"] == {"scanned": 1, "advanced": 1}
    assert result["transitions"][0]["new_stage"] == dunning.STAGE_RESTRICTED
    # The barn doc mirrors the new stage too (not just the boolean), so
    # /auth/me's dunning_status_for can read it without a subscription join.
    assert db.barns.rows[0]["dunning_stage"] == dunning.STAGE_RESTRICTED
    assert db.barns.rows[0]["dunning_restricted"] is True


def test_run_dunning_tick_is_idempotent_on_a_second_pass(monkeypatch):
    monkeypatch.delenv("STRIPE_API_KEY", raising=False)
    db = _FakeDB()
    long_ago = (datetime.now(timezone.utc) - timedelta(days=61)).isoformat()
    db.subscriptions.rows.append(_sub_row(
        dunning_stage=dunning.STAGE_RESTRICTED, dunning_started_at=long_ago,
        dunning_fee_cents=dunning.REINSTATEMENT_FEE_CENTS,
    ))
    db.barns.rows.append({"id": "barn-dunning-1", "status": "active"})

    asyncio.run(dunning.run_dunning_tick(db))
    result = asyncio.run(dunning.run_dunning_tick(db))
    assert result["stats"] == {"scanned": 1, "advanced": 0}


# ---------------------------------------------------------------------------
# dunning_status_for (second slice) — /auth/me's read of the barn's own
# dunning stage, no subscription join.
# ---------------------------------------------------------------------------

def test_dunning_status_for_no_user_is_safe():
    db = _FakeDB()
    result = asyncio.run(dunning.dunning_status_for(db, None))
    assert result == {"stage": dunning.STAGE_NONE, "restricted": False}


def test_dunning_status_for_missing_barn_defaults_to_none():
    db = _FakeDB()
    result = asyncio.run(dunning.dunning_status_for(db, {"id": "u", "barn_id": "no-such-barn"}))
    assert result == {"stage": dunning.STAGE_NONE, "restricted": False}


def test_dunning_status_for_reads_stamped_barn_stage():
    db = _FakeDB()
    db.barns.rows.append({
        "id": "barn-1", "status": "active",
        "dunning_stage": dunning.STAGE_FINAL_NOTICE, "dunning_restricted": False,
    })
    result = asyncio.run(dunning.dunning_status_for(db, {"id": "u", "barn_id": "barn-1"}))
    assert result == {"stage": dunning.STAGE_FINAL_NOTICE, "restricted": False}


def test_dunning_status_for_restricted_barn():
    db = _FakeDB()
    db.barns.rows.append({
        "id": "barn-1", "status": "active",
        "dunning_stage": dunning.STAGE_RESTRICTED, "dunning_restricted": True,
    })
    result = asyncio.run(dunning.dunning_status_for(db, {"id": "u", "barn_id": "barn-1"}))
    assert result == {"stage": dunning.STAGE_RESTRICTED, "restricted": True}


def test_payment_recovery_also_clears_barn_dunning_stage(monkeypatch):
    """sync_dunning_state's recovery branch resets the barn's stamped stage
    to STAGE_NONE too, not just the boolean -- covers the other call site
    dunning_status_for reads from."""
    monkeypatch.delenv("STRIPE_API_KEY", raising=False)
    db = _FakeDB()
    db.subscriptions.rows.append(_sub_row(
        dunning_stage=dunning.STAGE_WARNING,
        dunning_started_at=(datetime.now(timezone.utc) - timedelta(days=10)).isoformat(),
    ))
    db.barns.rows.append({
        "id": "barn-dunning-1", "status": "active",
        "dunning_stage": dunning.STAGE_WARNING, "dunning_restricted": False,
    })

    result = asyncio.run(dunning.sync_dunning_state(
        db, subscription_id="sub_dunning_1", status="active",
    ))
    assert result["changed"] is True
    assert db.barns.rows[0]["dunning_stage"] == dunning.STAGE_NONE
    assert db.barns.rows[0]["dunning_restricted"] is False


# ---------------------------------------------------------------------------
# Subscription email dispatcher — new dunning_* event keys
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("key", [
    "dunning_warning", "dunning_final_notice", "dunning_suspended_fee",
    "dunning_restricted", "dunning_restored",
])
def test_dunning_event_keys_registered(key):
    assert key in dispatcher.KNOWN_EVENT_KEYS
    assert key in dispatcher.SUBJECTS
    assert key in dispatcher.TEMPLATES


def test_dispatcher_sends_dunning_email_and_pulls_queue():
    db = _FakeDB()
    started = (datetime.now(timezone.utc) - timedelta(days=50)).isoformat()
    db.subscriptions.rows.append(_sub_row(
        pending_emails=["dunning_suspended_fee"], dunning_started_at=started,
    ))
    db.users.rows[0].update({"email": "owner@example.com", "full_name": "Jamie Rider"})

    sent = []

    async def fake_send(**kwargs):
        sent.append(kwargs)
        # A real send's answer: since FF-29-R007 PR 2, "dev_logged" reached nobody and is recorded as such.
        return {"status": "sent", "id": "msg-dunning-1", "dev": False}

    async def _run():
        return await dispatcher.run_subscription_email_pass(db, {"send": fake_send})

    stats = asyncio.run(_run())

    assert stats["sent"] == 1
    assert sent[0]["to"] == "owner@example.com"
    assert sent[0]["template"] == "dunning_suspended_fee"
    assert "dunning_suspended_fee" not in db.subscriptions.rows[0].get("pending_emails", [])
    log_row = db.subscription_email_log.rows[0]
    assert log_row["status"] == "sent"


# P01-E (ADM-005, D-08): the fail-closed audit tier (Assist reads; money,
# messaging and critical actions) refuses unless the store acknowledges the
# row. Give it an in-memory acknowledging store; nothing here asserts on it.
@pytest.fixture(autouse=True)
def _p01e_audit_store(monkeypatch):
    from audit_test_support import fake_audit_store
    fake_audit_store(monkeypatch)

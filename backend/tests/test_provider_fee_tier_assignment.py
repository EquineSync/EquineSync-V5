"""G1 — fee-tier assignment for providers and trainers.

The founder's Provider Payments and Platform Fee Policy (PR #29) made
platform_fee_cents() honour a per-user pricing tier and an enterprise
override, but nothing ever WROTE `provider_billing_tier` or
`provider_billing_fee_bps_override` on a user row -- so every provider and
trainer paid the 1.5% standard rate in practice. This slice adds the
writer, on the platform-tier billing router (routes/admin_billing_actions.py),
because assigning a tier changes what EquineSync earns on that user's every
future payment.

What these tests pin:
  * the policy math in core/provider_payments.py: which tiers are
    assignable, that enterprise requires an override inside the §19 band
    (50-75 bps), and that every other tier clears any stale override
    (an override takes precedence in effective_fee_bps, so leaving one
    behind would keep charging the old negotiated rate silently);
  * the endpoint's authority gate (platform billing roles only), its
    target checks (must exist, must be a provider or trainer), the
    user-row write, the billing_actions ledger entry, and idempotency;
  * end to end: what the endpoint stores is exactly what
    platform_fee_cents() reads at checkout, so the assigned rate is the
    charged rate.

Fake DB, no live Mongo, no network -- same harness shape as
test_provider_payment_refund_void.py.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any, Dict, List

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from idempotency_test_support import auto_keyed  # noqa: E402
from privileged_session_support import proven_verdict  # noqa: E402  (P01-D: the verdict the auth layer attaches)

os.environ.setdefault("MONGO_URL", "mongodb://localhost:27017/test")
os.environ.setdefault("DB_NAME", "equinesync_test")

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from core import provider_payments as pp  # noqa: E402
from routes.admin_billing_actions import build_router as build_admin_router  # noqa: E402
from audit_test_support import fake_audit_store  # noqa: E402


@pytest.fixture(autouse=True)
def _acknowledging_audit_store(monkeypatch):
    """D-08a (G1c): the provider fee-tier read is a fail-closed read; its access row must be acknowledged before the answer leaves, so the fake
    app gets an in-memory acknowledging audit store. The read is refused with 503 otherwise."""
    return fake_audit_store(monkeypatch)


# ---------------------------------------------------------------------------
# Fake DB primitives (mirrors tests/test_provider_payment_refund_void.py)
# ---------------------------------------------------------------------------

def _matches(doc: Dict[str, Any], query: Dict[str, Any]) -> bool:
    def holds(value, expected):
        if isinstance(expected, dict) and set(expected) == {"$exists"}:  # the action runner's fenced write
            return (value is not None) == expected["$exists"]
        if isinstance(expected, dict) and set(expected) == {"$not"}:  # as MongoDB: a missing field matches
            return value is None or not value >= expected["$not"]["$gte"]
        return value == expected
    return all(holds(doc.get(k), v) for k, v in (query or {}).items())


def _project(doc: Dict[str, Any], projection) -> Dict[str, Any]:
    if not projection or projection == {"_id": 0}:
        return {k: v for k, v in doc.items() if k != "_id"}
    included = {k for k, v in projection.items() if v and k != "_id"}
    return {k: doc.get(k) for k in included if k in doc}


class _Collection:
    def __init__(self, rows=None):
        self.rows: List[Dict[str, Any]] = list(rows or [])

    async def find_one(self, query, projection=None):
        for row in self.rows:
            if _matches(row, query):
                return _project(row, projection)
        return None

    async def insert_one(self, doc):
        self.rows.append(dict(doc))

    async def update_one(self, query, update, upsert=False):
        for row in self.rows:
            if _matches(row, query):
                row.update((update or {}).get("$set", {}))
                return type("UpdateResult", (), {"matched_count": 1})()
        return type("UpdateResult", (), {"matched_count": 0})()


class _FakeDB:
    def __init__(self):
        self.users = _Collection([])
        self.billing_actions = _Collection([])

    def __getitem__(self, name):
        return getattr(self, name)


def _client(user: Dict[str, Any], db: _FakeDB):
    async def get_current_user():
        return dict(user)

    app = FastAPI()
    app.include_router(build_admin_router(db=db, get_current_user=get_current_user), prefix="/api")
    return auto_keyed(TestClient(app))


def _billing_admin(**over):
    row = {"id": "billing-admin-1", "platform_role": "billing_admin", "_privileged_session": proven_verdict()}
    row.update(over)
    return row


def _vet(**over):
    row = {"id": "vet-1", "role": "veterinarian", "full_name": "Dr. Vet", "email": "vet@example.com"}
    row.update(over)
    return row


PUT = "/api/admin/billing/providers/vet-1/fee-tier"
GET = "/api/admin/billing/providers/vet-1/fee-tier"


# ---------------------------------------------------------------------------
# Policy math (pure)
# ---------------------------------------------------------------------------

def test_normalize_accepts_each_fixed_tier_and_clears_override():
    for tier in ("free", "payg", "standard", "pro"):
        assert pp.normalize_fee_tier_assignment(tier, None) == (tier, None)
    assert pp.normalize_fee_tier_assignment("  PRO ", None) == ("pro", None)


def test_normalize_enterprise_requires_override_inside_band():
    assert pp.normalize_fee_tier_assignment("enterprise", 50) == ("enterprise", 50)
    assert pp.normalize_fee_tier_assignment("enterprise", 75) == ("enterprise", 75)
    with pytest.raises(HTTPException) as e:
        pp.normalize_fee_tier_assignment("enterprise", None)
    assert e.value.status_code == 422
    for bad in (49, 76, 0, 150):
        with pytest.raises(HTTPException) as e:
            pp.normalize_fee_tier_assignment("enterprise", bad)
        assert e.value.status_code == 422, bad


def test_normalize_rejects_override_on_fixed_tier_and_unknown_tier():
    with pytest.raises(HTTPException) as e:
        pp.normalize_fee_tier_assignment("pro", 60)
    assert e.value.status_code == 422
    with pytest.raises(HTTPException) as e:
        pp.normalize_fee_tier_assignment("platinum", None)
    assert e.value.status_code == 422


def test_effective_fee_bps_matches_platform_fee_cents_precedence():
    # override wins outright and is not clamped; tier lookup is clamped;
    # unknown/missing falls back to standard.
    assert pp.effective_fee_bps(None, None) == pp.STANDARD_FEE_BPS_DEFAULT
    assert pp.effective_fee_bps("pro", None) == 100
    assert pp.effective_fee_bps("free", None) == 200
    assert pp.effective_fee_bps("enterprise", 60) == 60
    assert pp.effective_fee_bps("pro", 60) == 60  # stale override would win -- why assignment clears it
    for tier, override in (("pro", None), ("enterprise", 60), (None, None), ("free", None)):
        assert pp.platform_fee_cents(10_000, tier=tier, override_bps=override) == (
            10_000 * pp.effective_fee_bps(tier, override) // 10_000)


def test_fee_schedule_lists_every_assignable_tier():
    schedule = pp.fee_schedule()
    names = {row["tier"] for row in schedule["tiers"]}
    assert names == set(pp.ASSIGNABLE_TIERS)
    enterprise = next(row for row in schedule["tiers"] if row["tier"] == "enterprise")
    assert enterprise["requires_override"] is True
    assert (enterprise["override_min_bps"], enterprise["override_max_bps"]) == (50, 75)
    assert schedule["max_fee_cents"] == 4_000


# ---------------------------------------------------------------------------
# Endpoint -- authority and target checks
# ---------------------------------------------------------------------------

def test_requires_platform_billing_authority():
    db = _FakeDB()
    db.users.rows.append(_vet())
    for actor in ({"id": "s", "platform_role": "support_admin", "_privileged_session": proven_verdict()},
                  {"id": "a", "role": "admin", "barn_id": "barn-1"}):
        client = _client(actor, db)
        assert client.get("/api/admin/billing/fee-tiers").status_code == 403
        assert client.get(GET).status_code == 403
        r = client.put(PUT, json={"tier": "pro", "reason": "x"})
        assert r.status_code == 403, r.text
    assert db.users.rows[0].get("provider_billing_tier") is None
    assert db.billing_actions.rows == []


def test_unknown_user_is_404_and_non_provider_role_is_409():
    db = _FakeDB()
    db.users.rows.append({"id": "owner-1", "role": "horse_owner"})
    client = _client(_billing_admin(), db)

    assert client.put(PUT, json={"tier": "pro", "reason": "x"}).status_code == 404
    r = client.put("/api/admin/billing/providers/owner-1/fee-tier", json={"tier": "pro", "reason": "x"})
    assert r.status_code == 409, r.text
    assert "providers and trainers" in r.json()["detail"]
    assert db.billing_actions.rows == []


# ---------------------------------------------------------------------------
# Endpoint -- assignment
# ---------------------------------------------------------------------------

def test_read_before_any_assignment_reports_the_policy_default():
    db = _FakeDB()
    db.users.rows.append(_vet())
    r = _client(_billing_admin(), db).get(GET)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["tier"] == "standard" and body["assigned"] is False
    assert body["effective_bps"] == pp.STANDARD_FEE_BPS_DEFAULT
    assert body["override_bps"] is None


def test_assign_pro_writes_user_row_ledger_and_reports_effective_rate():
    db = _FakeDB()
    db.users.rows.append(_vet())
    client = _client(_billing_admin(), db)

    r = client.put(PUT, json={"tier": "pro", "reason": "Pro plan signed 8 Sep"})

    assert r.status_code == 200, r.text
    body = r.json()
    assert body["previous"]["assigned"] is False and body["previous"]["tier"] == "standard"
    assert body["current"]["tier"] == "pro" and body["current"]["effective_bps"] == 100
    row = db.users.rows[0]
    assert row["provider_billing_tier"] == "pro"
    assert row["provider_billing_fee_bps_override"] is None
    assert row["provider_billing_tier_updated_by"] == "billing-admin-1"
    assert row["provider_billing_tier_reason"] == "Pro plan signed 8 Sep"
    assert len(db.billing_actions.rows) == 1
    entry = db.billing_actions.rows[0]
    assert entry["action"] == "fee_tier.assign" and entry["tier"] == "platform"
    assert entry["provider_user_id"] == "vet-1"
    assert entry["previous_fee_tier"] is None and entry["new_fee_tier"] == "pro"
    assert entry["effective_bps"] == 100
    assert entry["performed_by_platform_role"] == "billing_admin"


def test_assign_enterprise_stores_negotiated_override():
    db = _FakeDB()
    db.users.rows.append(_vet())
    client = _client(_billing_admin(), db)

    r = client.put(PUT, json={"tier": "enterprise", "override_bps": 60, "reason": "Contract E-12"})

    assert r.status_code == 200, r.text
    assert r.json()["current"]["effective_bps"] == 60
    row = db.users.rows[0]
    assert (row["provider_billing_tier"], row["provider_billing_fee_bps_override"]) == ("enterprise", 60)


def test_assignment_validation_errors_are_422_and_write_nothing():
    db = _FakeDB()
    db.users.rows.append(_vet())
    client = _client(_billing_admin(), db)
    for payload in (
        {"tier": "enterprise", "reason": "no override"},
        {"tier": "enterprise", "override_bps": 80, "reason": "outside band"},
        {"tier": "pro", "override_bps": 60, "reason": "override on fixed tier"},
        {"tier": "platinum", "reason": "unknown tier"},
        {"tier": "pro"},  # missing reason
    ):
        r = client.put(PUT, json=payload)
        assert r.status_code == 422, (payload, r.text)
    assert db.users.rows[0].get("provider_billing_tier") is None
    assert db.billing_actions.rows == []


def test_moving_off_enterprise_clears_the_override():
    """The correctness case: an override beats the tier in effective_fee_bps,
    so a standard assignment that left the old 60 bps behind would keep
    charging 0.60% while the row claimed 'standard'."""
    db = _FakeDB()
    db.users.rows.append(_vet(provider_billing_tier="enterprise", provider_billing_fee_bps_override=60))
    client = _client(_billing_admin(), db)

    r = client.put(PUT, json={"tier": "standard", "reason": "Contract ended"})

    assert r.status_code == 200, r.text
    assert r.json()["previous"] == {**r.json()["previous"], "tier": "enterprise", "override_bps": 60}
    row = db.users.rows[0]
    assert row["provider_billing_tier"] == "standard"
    assert row["provider_billing_fee_bps_override"] is None
    assert pp.platform_fee_cents(10_000, tier=row["provider_billing_tier"],
                                 override_bps=row["provider_billing_fee_bps_override"]) == 150
    entry = db.billing_actions.rows[0]
    assert (entry["previous_fee_tier"], entry["previous_override_bps"]) == ("enterprise", 60)
    assert (entry["new_fee_tier"], entry["new_override_bps"]) == ("standard", None)


def test_reassigning_the_same_tier_is_a_noop_with_no_ledger_entry():
    db = _FakeDB()
    db.users.rows.append(_vet(provider_billing_tier="pro", provider_billing_fee_bps_override=None))
    client = _client(_billing_admin(), db)

    r = client.put(PUT, json={"tier": "pro", "reason": "again"})

    assert r.status_code == 200, r.text
    assert r.json()["noop"] is True
    assert db.billing_actions.rows == []


def test_trainer_is_eligible():
    db = _FakeDB()
    db.users.rows.append({"id": "trainer-1", "role": "trainer", "full_name": "Coach"})
    client = _client(_billing_admin(), db)
    r = client.put("/api/admin/billing/providers/trainer-1/fee-tier", json={"tier": "free", "reason": "PAYG"})
    assert r.status_code == 200, r.text
    assert r.json()["current"]["effective_bps"] == 200


def test_assigned_rate_is_the_rate_checkout_will_charge():
    """End to end at the data layer: the two fields the endpoint writes are
    exactly the two fields both Connect checkouts read into
    platform_fee_cents(), so the assigned rate is the charged rate."""
    db = _FakeDB()
    db.users.rows.append(_vet())
    client = _client(_billing_admin(), db)

    def charged(total_cents: int) -> int:
        row = db.users.rows[0]
        return pp.platform_fee_cents(
            total_cents,
            tier=row.get("provider_billing_tier"),
            override_bps=row.get("provider_billing_fee_bps_override"),
        )

    assert charged(10_000) == 150  # nothing assigned yet: standard 1.5%
    assert client.put(PUT, json={"tier": "pro", "reason": "x"}).status_code == 200
    assert charged(10_000) == 100  # pro 1.0%
    assert client.put(PUT, json={"tier": "enterprise", "override_bps": 50, "reason": "x"}).status_code == 200
    assert charged(10_000) == 50  # enterprise 0.50%
    assert charged(1_000_000) == 4_000  # the $40 cap still binds
    assert client.put(PUT, json={"tier": "free", "reason": "x"}).status_code == 200
    assert charged(10_000) == 200  # free/PAYG 2.0%, override cleared

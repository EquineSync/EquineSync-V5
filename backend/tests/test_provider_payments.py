"""G1 provider payments — Stripe Connect onboarding, invoicing, and
owner-facing checkout (core/provider_payments.py, routes/service_provider_payments.py).

Founder decision (6 Sep): real Stripe Connect money movement, not
manual/bookkeeping tracking — see the module docstrings for what's
deliberately deferred (a founder-set commission rate, payout-cadence
override, 1099-K reporting).

No live Mongo, no live Stripe, no network — a fake DB + a fake Stripe
client, mirroring the pattern established by
test_stripe_test_mode_activation_proof.py and
test_refund_void_credit_authority.py.
"""
from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path
from typing import Any, Dict, List

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

os.environ.setdefault("MONGO_URL", "mongodb://localhost:27017/test")
os.environ.setdefault("DB_NAME", "equinesync_test")

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from core import provider_payments as pp  # noqa: E402
from routes.service_provider_payments import build_router as build_router  # noqa: E402


# ---------------------------------------------------------------------------
# Fake DB primitives
# ---------------------------------------------------------------------------

def _value(doc: Dict[str, Any], key: str) -> Any:
    actual: Any = doc
    for part in key.split("."):
        if not isinstance(actual, dict):
            return None
        actual = actual.get(part)
    return actual


def _matches(row: Dict[str, Any], query: Dict[str, Any]) -> bool:
    for key, expected in query.items():
        if key == "$or":
            if not any(_matches(row, sub) for sub in expected):
                return False
            continue
        actual = _value(row, key)
        if isinstance(expected, dict) and "$exists" in expected:
            if (actual is not None) != expected["$exists"]:
                return False
        elif isinstance(expected, dict) and "$in" in expected:
            if actual not in expected["$in"]:
                return False
        elif isinstance(expected, dict) and "$ne" in expected:
            if actual == expected["$ne"]:
                return False
        elif isinstance(actual, list) and not isinstance(expected, (list, dict)):
            if expected not in actual:  # Mongo matches a scalar against array members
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
                for key, value in (update or {}).get("$inc", {}).items():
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
        self.provider_payouts = _Collection([])
        self.notifications = _Collection([])

    def __getitem__(self, name):
        return getattr(self, name)


class _FakeStripeObj(dict):
    def to_dict(self):
        return dict(self)


class _FakeStripeClient:
    def __init__(self, calls):
        self.calls = calls
        self.v1 = self
        self.accounts = type("Accounts", (), {"create": self._account_create})()
        self.account_links = type("AccountLinks", (), {"create": self._link_create})()
        self.checkout = type("Checkout", (), {"sessions": type("Sessions", (), {"create": self._checkout_create})()})()

    def _account_create(self, params):
        self.calls.append({"kind": "account", "params": params})
        return _FakeStripeObj({"id": "acct_test_1", "charges_enabled": False, "payouts_enabled": False})

    def _link_create(self, params):
        self.calls.append({"kind": "account_link", "params": params})
        return _FakeStripeObj({"url": "https://connect.stripe.com/setup/test"})

    def _checkout_create(self, params, options=None):
        self.calls.append({"kind": "checkout_session", "params": params})
        return _FakeStripeObj({"id": "cs_test_provider_1", "url": "https://checkout.stripe.com/c/test_provider"})


def _client(user: Dict[str, Any], db: _FakeDB | None = None):
    fake_db = db or _FakeDB()

    async def get_current_user():
        return dict(user)

    app = FastAPI()
    app.include_router(build_router(db=fake_db, get_current_user=get_current_user), prefix="/api")
    return TestClient(app), fake_db


def _provider(**overrides):
    row = {"id": "vet-1", "role": "veterinarian", "barn_id": "barn-1", "email": "vet@example.com", "full_name": "Dr. Vet"}
    row.update(overrides)
    return row


def _owner(**overrides):
    row = {"id": "owner-1", "role": "horse_owner", "barn_id": "barn-1"}
    row.update(overrides)
    return row


def _horse_and_grant(db, horse_id="horse-1", owner_id="owner-1", provider_user_id="vet-1"):
    db.horses.rows.append({"id": horse_id, "barn_id": "barn-1", "owner_id": owner_id, "name": "Bella"})
    db.horse_provider_assignments.rows.append({
        "id": "hpa-1", "horse_id": horse_id, "barn_id": "barn-1",
        "provider_user_id": provider_user_id, "status": "active", "category": "vet",
    })


# ---------------------------------------------------------------------------
# Pure helpers
# ---------------------------------------------------------------------------

def test_platform_fee_defaults_to_standard_rate():
    # D1: no tier given -> the 1.5% standard rate (§3, §5).
    assert pp.platform_fee_cents(10000) == 150  # 1.5% of $100.00


def test_platform_fee_tier_lookup():
    assert pp.platform_fee_cents(10000, tier="free") == 200   # 2.0%
    assert pp.platform_fee_cents(10000, tier="payg") == 200   # 2.0%
    assert pp.platform_fee_cents(10000, tier="standard") == 150  # 1.5%
    assert pp.platform_fee_cents(10000, tier="pro") == 100    # 1.0%
    # Unrecognized/blank tier falls back to the standard rate, not zero.
    assert pp.platform_fee_cents(10000, tier="") == 150
    assert pp.platform_fee_cents(10000, tier="nonsense") == 150
    assert pp.platform_fee_cents(10000, tier=None) == 150
    # Case-insensitive.
    assert pp.platform_fee_cents(10000, tier="PRO") == 100


def test_platform_fee_dollar_cap():
    # $40 cap (§4): the lesser of the percentage and $40.00.
    # 1.5% of $10,000.00 would be $150.00 -- capped to $40.00.
    assert pp.platform_fee_cents(1_000_000) == pp.MAX_FEE_CENTS
    assert pp.platform_fee_cents(1_000_000, tier="pro") == pp.MAX_FEE_CENTS
    # Just under the cap threshold at the standard rate stays percentage-based.
    under_cap_total = 2_000_00  # $2,000.00 -> 1.5% = $30.00, under the cap
    assert pp.platform_fee_cents(under_cap_total) == 3000


def test_platform_fee_ordinary_ceiling_clamps_tier_lookup():
    # §6: absent a negotiated exception, no ordinary rate exceeds 2.0%,
    # even if a bad TIER_BPS entry somehow exceeded it.
    assert pp.ORDINARY_MAX_BPS == 200
    assert pp.platform_fee_cents(10000, tier="free") <= (10000 * pp.ORDINARY_MAX_BPS) // 10_000


def test_platform_fee_override_bps_bypasses_tier_and_ceiling():
    # §19: Enterprise negotiated rates (e.g. 60 bps = 0.60%) are used as-is,
    # not looked up from TIER_BPS, and are not clamped against
    # ORDINARY_MAX_BPS (that ceiling exists to bound *un-negotiated* rates).
    assert pp.platform_fee_cents(10000, override_bps=60) == 60  # 0.60% of $100
    # override_bps wins even if a tier is also passed.
    assert pp.platform_fee_cents(10000, tier="free", override_bps=50) == 50
    # A cap-exceeding negotiated rate is still capped at $40 (the fee cap
    # is separate from, and always applied on top of, any rate decision).
    assert pp.platform_fee_cents(1_000_000, override_bps=60) == pp.MAX_FEE_CENTS
    # Negative overrides never produce a negative fee.
    assert pp.platform_fee_cents(10000, override_bps=-5) == 0


@pytest.mark.parametrize("account,expected", [
    ({"charges_enabled": True, "payouts_enabled": True}, pp.CONNECT_STATUS_ACTIVE),
    ({"charges_enabled": True, "payouts_enabled": False, "details_submitted": True}, pp.CONNECT_STATUS_RESTRICTED),
    ({"charges_enabled": False, "payouts_enabled": False, "details_submitted": False}, pp.CONNECT_STATUS_PENDING),
])
def test_connect_status_from_account(account, expected):
    assert pp.connect_status_from_account(account) == expected


def test_compute_provider_invoice_money():
    items = [{"amount": 100.0}, {"amount": 50.0}]
    subtotal, discount, tax_rate, tax_amount, total = pp.compute_provider_invoice_money(items, 10, 8)
    assert subtotal == 150.0
    assert discount == 10.0
    assert tax_amount == round(140 * 0.08, 2)
    assert total == round(150 - 10 + tax_amount, 2)


# ---------------------------------------------------------------------------
# Connect onboarding
# ---------------------------------------------------------------------------

def test_onboarding_requires_provider_role():
    client, _ = _client({"id": "u", "role": "horse_owner", "barn_id": "barn-1"})
    r = client.post("/api/service-provider/connect/onboarding-link")
    assert r.status_code == 403


class _RefusingStripeClient(_FakeStripeClient):
    """Stripe refuses account creation when the live account is not a Connect platform."""
    def _account_create(self, params):
        import stripe
        self.calls.append({"kind": "account_refused"})
        raise stripe.StripeError("Your account cannot currently make live charges" )


def test_onboarding_creates_account_and_link_test_key(monkeypatch):
    monkeypatch.setenv("STRIPE_API_KEY", "sk_test_provider_proof")
    calls: List[Dict[str, Any]] = []
    monkeypatch.setattr("routes.service_provider_payments.stripe_client", lambda api_key=None: _FakeStripeClient(calls))
    db = _FakeDB()
    db.users.rows.append(_provider())
    client, _ = _client(_provider(), db)

    r = client.post("/api/service-provider/connect/onboarding-link")

    assert r.status_code == 200, r.text
    assert r.json()["url"] == "https://connect.stripe.com/setup/test"
    assert [c["kind"] for c in calls] == ["account", "account_link"]
    assert db.users.rows[0]["stripe_connect_account_id"] == "acct_test_1"
    assert db.users.rows[0]["stripe_connect_status"] == pp.CONNECT_STATUS_NOT_STARTED
    # D4 (Legal-Payee Principle): defaults to "individual" when not specified.
    assert calls[0]["params"]["business_type"] == "individual"
    assert db.users.rows[0]["stripe_connect_business_type"] == "individual"


def test_onboarding_fails_closed_when_connect_platform_is_not_enabled(monkeypatch):
    """Stripe rejects accounts.create until the platform is enabled for Connect
    (cutover plan 4.2). The route answers 503 with a disclosure-safe message and
    writes no Connect fields, instead of a bare 500 with the Stripe text."""
    monkeypatch.setenv("STRIPE_API_KEY", "sk_test_provider_proof")
    calls: List[Dict[str, Any]] = []
    monkeypatch.setattr("routes.service_provider_payments.stripe_client", lambda api_key=None: _RefusingStripeClient(calls))
    db = _FakeDB()
    db.users.rows.append(_provider())
    client, _ = _client(_provider(), db)

    r = client.post("/api/service-provider/connect/onboarding-link")
    assert r.status_code == 503, r.text
    assert "Stripe Connect platform" in r.json()["detail"]
    assert calls == [{"kind": "account_refused"}]
    stored = [row for coll in (getattr(db, "users", None), getattr(db, "barns", None)) if coll for row in coll.rows]
    assert all(not row.get("stripe_connect_account_id") for row in stored)


def test_onboarding_accepts_company_business_type(monkeypatch):
    # D4: an incorporated practice onboards as the entity, not the
    # individual practitioner (§4 of the KYC policy).
    monkeypatch.setenv("STRIPE_API_KEY", "sk_test_provider_proof")
    calls: List[Dict[str, Any]] = []
    monkeypatch.setattr("routes.service_provider_payments.stripe_client", lambda api_key=None: _FakeStripeClient(calls))
    db = _FakeDB()
    db.users.rows.append(_provider())
    client, _ = _client(_provider(), db)

    r = client.post("/api/service-provider/connect/onboarding-link", json={"business_type": "company"})

    assert r.status_code == 200, r.text
    assert calls[0]["params"]["business_type"] == "company"
    assert db.users.rows[0]["stripe_connect_business_type"] == "company"


def test_onboarding_reuses_existing_account(monkeypatch):
    monkeypatch.setenv("STRIPE_API_KEY", "sk_test_provider_proof")
    calls: List[Dict[str, Any]] = []
    monkeypatch.setattr("routes.service_provider_payments.stripe_client", lambda api_key=None: _FakeStripeClient(calls))
    db = _FakeDB()
    db.users.rows.append(_provider(stripe_connect_account_id="acct_existing"))
    client, _ = _client(_provider(stripe_connect_account_id="acct_existing"), db)

    r = client.post("/api/service-provider/connect/onboarding-link")

    assert r.status_code == 200, r.text
    assert [c["kind"] for c in calls] == ["account_link"]  # no new account created
    assert calls[0]["params"]["account"] == "acct_existing"


def test_live_onboarding_requires_founder_readiness(monkeypatch):
    monkeypatch.setenv("STRIPE_API_KEY", "rk_live_provider_proof")
    monkeypatch.delenv("STRIPE_LIVE_PROVIDER_PAYMENTS_ENABLED", raising=False)
    calls: List[Dict[str, Any]] = []
    monkeypatch.setattr("routes.service_provider_payments.stripe_client", lambda api_key=None: _FakeStripeClient(calls))
    db = _FakeDB()
    db.users.rows.append(_provider())
    client, _ = _client(_provider(), db)

    r = client.post("/api/service-provider/connect/onboarding-link")

    assert r.status_code == 503, r.text
    assert calls == []


def test_connect_status_not_started_by_default():
    client, _ = _client(_provider())
    r = client.get("/api/service-provider/connect/status")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == pp.CONNECT_STATUS_NOT_STARTED and body["stripe_connect_account_id"] is None
    # KYC-1 (8 Sep 2026): the status endpoint also carries payout eligibility.
    assert body["payout_eligibility"]["status"] == "not_started"
    assert body["payout_eligibility"]["next_action"] == "start_onboarding"


# ---------------------------------------------------------------------------
# Provider invoice creation
# ---------------------------------------------------------------------------

def test_create_invoice_requires_horse_grant():
    db = _FakeDB()
    db.horses.rows.append({"id": "horse-1", "barn_id": "barn-1", "owner_id": "owner-1", "name": "Bella"})
    client, _ = _client(_provider(), db)

    r = client.post("/api/service-provider/invoices", json={
        "horse_id": "horse-1", "items": [{"description": "Exam", "amount": 100}],
    })
    assert r.status_code == 404  # no active grant


def test_create_invoice_happy_path():
    db = _FakeDB()
    _horse_and_grant(db)
    client, _ = _client(_provider(), db)

    r = client.post("/api/service-provider/invoices", json={
        "horse_id": "horse-1", "items": [{"description": "Exam", "amount": 150}], "tax_rate": 8,
    })
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["owner_id"] == "owner-1"
    assert body["status"] == "open"
    assert body["subtotal"] == 150.0
    assert body["provider_user_id"] == "vet-1"


def test_create_invoice_404_when_horse_has_no_owner():
    db = _FakeDB()
    db.horses.rows.append({"id": "horse-1", "barn_id": "barn-1", "owner_id": None, "name": "Bella"})
    db.horse_provider_assignments.rows.append({
        "id": "hpa-1", "horse_id": "horse-1", "barn_id": "barn-1",
        "provider_user_id": "vet-1", "status": "active", "category": "vet",
    })
    client, _ = _client(_provider(), db)

    r = client.post("/api/service-provider/invoices", json={
        "horse_id": "horse-1", "items": [{"amount": 50}],
    })
    assert r.status_code == 409


def test_owner_sees_only_their_own_provider_invoices():
    db = _FakeDB()
    _horse_and_grant(db, horse_id="horse-1", owner_id="owner-1")
    _horse_and_grant(db, horse_id="horse-2", owner_id="owner-2")
    for hid, oid in (("horse-1", "owner-1"), ("horse-2", "owner-2")):
        db.provider_invoices.rows.append({
            "id": f"pinv-{hid}", "barn_id": "barn-1", "owner_id": oid,
            "horse_id": hid, "total": 100.0, "status": "open",
        })
    client, _ = _client(_owner(id="owner-1"), db)

    r = client.get("/api/provider-invoices")
    assert r.status_code == 200
    ids = [row["id"] for row in r.json()]
    assert ids == ["pinv-horse-1"]


# ---------------------------------------------------------------------------
# Owner-facing checkout
# ---------------------------------------------------------------------------

def test_checkout_requires_provider_onboarded():
    db = _FakeDB()
    db.users.rows.append(_provider())  # no stripe_connect_account_id
    db.provider_invoices.rows.append({
        "id": "pinv-1", "barn_id": "barn-1", "owner_id": "owner-1", "provider_user_id": "vet-1",
        "total": 100.0, "status": "open",
    })
    client, _ = _client(_owner(), db)

    r = client.post("/api/provider-invoices/pinv-1/checkout")
    assert r.status_code == 409


def test_checkout_creates_destination_charge_session(monkeypatch):
    monkeypatch.setenv("STRIPE_API_KEY", "sk_test_provider_proof")
    calls: List[Dict[str, Any]] = []
    monkeypatch.setattr("routes.service_provider_payments.stripe_client", lambda api_key=None: _FakeStripeClient(calls))
    db = _FakeDB()
    db.users.rows.append(_provider(stripe_connect_account_id="acct_1", stripe_connect_status="active"))
    db.provider_invoices.rows.append({
        "id": "pinv-1", "barn_id": "barn-1", "owner_id": "owner-1", "provider_user_id": "vet-1",
        "provider_name": "Dr. Vet", "horse_name": "Bella", "total": 100.0, "status": "open",
    })
    client, _ = _client(_owner(), db)

    r = client.post("/api/provider-invoices/pinv-1/checkout")

    assert r.status_code == 200, r.text
    assert r.json()["url"] == "https://checkout.stripe.com/c/test_provider"
    assert calls[0]["kind"] == "checkout_session"
    params = calls[0]["params"]
    # FD-2026-09-28-39: the owner pays the provider's $100 plus the 6% platform
    # service fee as one line; the fee is the application fee, so the provider
    # nets $100 exactly. Card only unless the rail says otherwise.
    assert params["line_items"][0]["price_data"]["unit_amount"] == 10600
    assert params["payment_intent_data"]["application_fee_amount"] == 600
    assert params["payment_method_types"] == ["card"]
    assert params["payment_intent_data"]["transfer_data"]["destination"] == "acct_1"
    row = db.provider_invoices.rows[0]
    assert row["stripe_checkout_session_id"] == "cs_test_provider_1"
    assert row["amount_charged_cents"] == 10600 and row["platform_service_fee_cents"] == 600
    assert row["payment_rail"] == "card" and row["pricing_version"] == "fd39-fee-inclusive"
    assert r.json()["amount_cents"] == 10600 and r.json()["platform_service_fee_cents"] == 600


def test_checkout_ignores_the_retired_provider_fee_tiers(monkeypatch):
    """FD-2026-09-28-39 retired the 2.0/1.5/1.0% tiers and the $40 cap; a
    provider's stored tier changes nothing."""
    monkeypatch.setenv("STRIPE_API_KEY", "sk_test_provider_proof")
    calls: List[Dict[str, Any]] = []
    monkeypatch.setattr("routes.service_provider_payments.stripe_client", lambda api_key=None: _FakeStripeClient(calls))
    db = _FakeDB()
    db.users.rows.append(_provider(
        stripe_connect_account_id="acct_1", stripe_connect_status="active",
        provider_billing_tier="pro",
    ))
    db.provider_invoices.rows.append({
        "id": "pinv-1", "barn_id": "barn-1", "owner_id": "owner-1", "provider_user_id": "vet-1",
        "provider_name": "Dr. Vet", "horse_name": "Bella", "total": 100.0, "status": "open",
    })
    client, _ = _client(_owner(), db)

    r = client.post("/api/provider-invoices/pinv-1/checkout")

    assert r.status_code == 200, r.text
    params = calls[0]["params"]
    assert params["payment_intent_data"]["application_fee_amount"] == 600


def test_checkout_applies_the_two_dollar_minimum_fee(monkeypatch):
    monkeypatch.setenv("STRIPE_API_KEY", "sk_test_provider_proof")
    calls: List[Dict[str, Any]] = []
    monkeypatch.setattr("routes.service_provider_payments.stripe_client", lambda api_key=None: _FakeStripeClient(calls))
    db = _FakeDB()
    db.users.rows.append(_provider(stripe_connect_account_id="acct_1", stripe_connect_status="active"))
    db.provider_invoices.rows.append({
        "id": "pinv-1", "barn_id": "barn-1", "owner_id": "owner-1", "provider_user_id": "vet-1",
        "provider_name": "Dr. Vet", "horse_name": "Bella", "total": 20.0, "status": "open",
    })
    client, _ = _client(_owner(), db)
    r = client.post("/api/provider-invoices/pinv-1/checkout")
    assert r.status_code == 200, r.text
    params = calls[0]["params"]
    assert params["payment_intent_data"]["application_fee_amount"] == 200   # 6% of $20 is $1.20; minimum $2.00 applies
    assert params["line_items"][0]["price_data"]["unit_amount"] == 2200


def test_bank_transfer_checkout_prices_the_discount_out_of_the_fee(monkeypatch):
    monkeypatch.setenv("STRIPE_API_KEY", "sk_test_provider_proof")
    calls: List[Dict[str, Any]] = []
    monkeypatch.setattr("routes.service_provider_payments.stripe_client", lambda api_key=None: _FakeStripeClient(calls))
    db = _FakeDB()
    db.users.rows.append(_provider(stripe_connect_account_id="acct_1", stripe_connect_status="active"))
    db.provider_invoices.rows.append({
        "id": "pinv-1", "barn_id": "barn-1", "owner_id": "owner-1", "provider_user_id": "vet-1",
        "provider_name": "Dr. Vet", "horse_name": "Bella", "total": 300.0, "status": "open",
    })
    client, _ = _client(_owner(), db)
    r = client.post("/api/provider-invoices/pinv-1/checkout", json={"payment_rail": "bank_transfer"})
    assert r.status_code == 200, r.text
    params = calls[0]["params"]
    assert params["payment_method_types"] == ["us_bank_account"]
    # $300 + 6% = $318.00 regular price; 2% of $318 = $6.36 off, out of the fee: $311.64 paid, fee $11.64, provider nets $300.
    assert params["line_items"][0]["price_data"]["unit_amount"] == 31164
    assert params["payment_intent_data"]["application_fee_amount"] == 1164
    assert 31164 - 1164 == 30000
    assert "4 business days" in params["custom_text"]["submit"]["message"] and "$25.00" in params["custom_text"]["submit"]["message"]
    assert params["payment_method_options"] == {"us_bank_account": {"verification_method": "instant"}}  # F-26-7
    row = db.provider_invoices.rows[0]
    assert row["payment_rail"] == "bank_transfer" and row["settlement_status"] == "awaiting_authorization"
    assert row["discount_cents"] == 636 and row["buyer_price_cents"] == 31800


# The Stripe request each rail made before FF-33-R001's metadata PR, written out rather than built from the code under
# test, so that the one new field is the only change (Q34 point 4 and Q35 on #1670: it runs live, with no switch).
_REQUEST_BEFORE_THE_METADATA = {
    "card": {
        "mode": "payment", "payment_method_types": ["card"],
        "line_items": [{"price_data": {"currency": "usd", "product_data": {"name": "Dr. Vet — Bella"}, "unit_amount": 10600},
                        "quantity": 1}],
        "payment_intent_data": {"application_fee_amount": 600, "transfer_data": {"destination": "acct_1"},
                                "metadata": {"provider_invoice_id": "pinv-1", "payee_kind": "individual"}},
        "metadata": {"provider_invoice_id": "pinv-1"},
        "success_url": "http://localhost:3000/billing/provider-invoices/pinv-1?paid=1",
        "cancel_url": "http://localhost:3000/billing/provider-invoices/pinv-1",
    },
    "bank_transfer": {
        "mode": "payment", "payment_method_types": ["us_bank_account"],
        "line_items": [{"price_data": {"currency": "usd", "product_data": {"name": "Dr. Vet — Bella"}, "unit_amount": 10388},
                        "quantity": 1}],
        "payment_intent_data": {"application_fee_amount": 388, "transfer_data": {"destination": "acct_1"},
                                "metadata": {"provider_invoice_id": "pinv-1", "payee_kind": "individual"}},
        "metadata": {"provider_invoice_id": "pinv-1"},
        "success_url": "http://localhost:3000/billing/provider-invoices/pinv-1?paid=1",
        "cancel_url": "http://localhost:3000/billing/provider-invoices/pinv-1",
        "custom_text": {"submit": {"message": "This payment is complete once your bank transfer settles, usually within 4 "
                                              "business days. A transfer returned unpaid cancels it and carries a $25.00 "
                                              "returned-payment fee."}},
        "payment_method_options": {"us_bank_account": {"verification_method": "instant"}},
    },
}


@pytest.mark.parametrize("rail", ["card", "bank_transfer"])
def test_the_checkout_names_its_destination_in_the_session_metadata_and_nothing_else_changes(monkeypatch, rail):
    """FF-33-R001's metadata PR (Q34 point 4 and Q35 on #1670): the session's own metadata names the account the
    destination charge pays, under `provider_connect_account_id`, the key the checkout lookup reads
    (core/provider_checkout_lookup.METADATA_KEY), so a session whose reply is lost is compared directly rather than
    by inference. The key is written out here because it is what Stripe stores. Every other field of the request,
    on both rails, is as it was before: this runs live, with no switch."""
    import copy
    monkeypatch.setenv("STRIPE_API_KEY", "sk_test_provider_proof")
    calls: List[Dict[str, Any]] = []
    monkeypatch.setattr("routes.service_provider_payments.stripe_client", lambda api_key=None: _FakeStripeClient(calls))
    db = _FakeDB()
    db.users.rows.append(_provider(stripe_connect_account_id="acct_1", stripe_connect_status="active"))
    db.provider_invoices.rows.append({
        "id": "pinv-1", "barn_id": "barn-1", "owner_id": "owner-1", "provider_user_id": "vet-1",
        "provider_name": "Dr. Vet", "horse_name": "Bella", "total": 100.0, "status": "open",
    })
    client, _ = _client(_owner(), db)

    r = client.post("/api/provider-invoices/pinv-1/checkout", json={"payment_rail": rail})

    assert r.status_code == 200, r.text
    params = calls[0]["params"]
    assert params["metadata"]["provider_connect_account_id"] == "acct_1"
    assert params["metadata"]["provider_connect_account_id"] == params["payment_intent_data"]["transfer_data"]["destination"]
    expected = copy.deepcopy(_REQUEST_BEFORE_THE_METADATA[rail])
    expected["metadata"]["provider_connect_account_id"] = "acct_1"
    assert params == expected


def test_bank_transfer_refused_when_its_live_flag_is_off(monkeypatch):
    monkeypatch.setenv("STRIPE_API_KEY", "sk_live_provider")
    monkeypatch.setenv("STRIPE_LIVE_PROVIDER_PAYMENTS_ENABLED", "true")
    monkeypatch.delenv("STRIPE_LIVE_PROVIDER_INVOICE_ACH_ENABLED", raising=False)
    calls: List[Dict[str, Any]] = []
    monkeypatch.setattr("routes.service_provider_payments.stripe_client", lambda api_key=None: _FakeStripeClient(calls))
    db = _FakeDB()
    db.users.rows.append(_provider(stripe_connect_account_id="acct_1", stripe_connect_status="active"))
    db.provider_invoices.rows.append({"id": "pinv-1", "barn_id": "barn-1", "owner_id": "owner-1", "provider_user_id": "vet-1", "total": 100.0, "status": "open"})
    client, _ = _client(_owner(), db)
    r = client.post("/api/provider-invoices/pinv-1/checkout", json={"payment_rail": "bank_transfer"})
    assert r.status_code == 409 and calls == []
    options = client.get("/api/provider-invoices/payment-options").json()
    assert [x["rail"] for x in options["rails"]] == ["card"]


def test_pricing_read_shows_the_owner_what_they_will_pay():
    db = _FakeDB()
    db.provider_invoices.rows.append({"id": "pinv-1", "barn_id": "barn-1", "owner_id": "owner-1", "provider_user_id": "vet-1", "total": 100.0, "status": "open"})
    client, _ = _client(_owner(), db)
    body = client.get("/api/provider-invoices/pinv-1/pricing").json()
    assert body["proceeds_cents"] == 10000 and body["platform_service_fee_cents"] == 600
    assert body["buyer_price_cents"] == 10600 and body["ach_price_cents"] == 10388
    other, _ = _client(_owner(id="owner-2"), db)
    assert other.get("/api/provider-invoices/pinv-1/pricing").status_code == 404


def test_checkout_rejects_non_open_invoice():
    db = _FakeDB()
    db.users.rows.append(_provider(stripe_connect_account_id="acct_1", stripe_connect_status="active"))
    db.provider_invoices.rows.append({
        "id": "pinv-1", "barn_id": "barn-1", "owner_id": "owner-1", "provider_user_id": "vet-1",
        "total": 100.0, "status": "paid",
    })
    client, _ = _client(_owner(), db)

    r = client.post("/api/provider-invoices/pinv-1/checkout")
    assert r.status_code == 409


# ---------------------------------------------------------------------------
# Webhook
# ---------------------------------------------------------------------------

def _webhook_client(db: _FakeDB):
    async def get_current_user():
        return {}

    app = FastAPI()
    app.include_router(build_router(db=db, get_current_user=get_current_user), prefix="/api")
    return TestClient(app)


def test_webhook_checkout_completed_marks_invoice_paid(monkeypatch):
    monkeypatch.delenv("STRIPE_PROVIDER_WEBHOOK_SECRET", raising=False)
    db = _FakeDB()
    db.provider_invoices.rows.append({"id": "pinv-1", "status": "open", "stripe_checkout_session_id": "cs_9", "amount_charged_cents": 30000, "currency": "USD"})
    client = _webhook_client(db)

    r = client.post("/api/webhook/stripe-provider-payments", json={
        "id": "evt_1", "type": "checkout.session.completed",
        "data": {"object": {"id": "cs_9", "amount_total": 30000, "currency": "usd", "payment_status": "paid", "metadata": {"provider_invoice_id": "pinv-1"}, "payment_intent": "pi_1"}},
    })
    assert r.status_code == 200, r.text
    assert db.provider_invoices.rows[0]["status"] == "paid"
    assert db.provider_invoices.rows[0]["stripe_payment_intent_id"] == "pi_1"


def test_webhook_account_updated_syncs_connect_status(monkeypatch):
    monkeypatch.delenv("STRIPE_PROVIDER_WEBHOOK_SECRET", raising=False)
    db = _FakeDB()
    db.users.rows.append(_provider(stripe_connect_account_id="acct_1", stripe_connect_status="pending"))
    client = _webhook_client(db)

    r = client.post("/api/webhook/stripe-provider-payments", json={
        "id": "evt_2", "type": "account.updated",
        "data": {"object": {"id": "acct_1", "charges_enabled": True, "payouts_enabled": True}},
    })
    assert r.status_code == 200, r.text
    assert db.users.rows[0]["stripe_connect_status"] == pp.CONNECT_STATUS_ACTIVE


def _stripe_signature(payload: bytes, secret: str) -> str:
    import hashlib, hmac, time
    ts = int(time.time())
    mac = hmac.new(secret.encode(), f"{ts}.".encode() + payload, hashlib.sha256).hexdigest()
    return f"t={ts},v1={mac}"


def test_webhook_accepts_connected_account_endpoint_secret(monkeypatch):
    """The platform endpoint and the connected-account endpoint sign with
    different secrets; account.updated for an Express account only ever arrives
    through the second one (cutover plan 4.2)."""
    import json
    monkeypatch.setenv("STRIPE_PROVIDER_WEBHOOK_SECRET", "whsec_platform_endpoint")
    monkeypatch.setenv("STRIPE_PROVIDER_CONNECT_WEBHOOK_SECRET", "whsec_connect_endpoint")
    monkeypatch.setenv("STRIPE_API_KEY", "sk_test_webhook_proof")
    db = _FakeDB()
    db.users.rows.append(_provider(stripe_connect_account_id="acct_1", stripe_connect_status="pending"))
    client = _webhook_client(db)
    payload = json.dumps({"id": "evt_connect_1", "object": "event", "type": "account.updated",
                          "data": {"object": {"id": "acct_1", "charges_enabled": True, "payouts_enabled": True}}}).encode()

    r = client.post("/api/webhook/stripe-provider-payments", content=payload,
                    headers={"Stripe-Signature": _stripe_signature(payload, "whsec_connect_endpoint"),
                             "Content-Type": "application/json"})
    assert r.status_code == 200, r.text
    assert db.users.rows[0]["stripe_connect_status"] == pp.CONNECT_STATUS_ACTIVE

    other = payload.replace(b"evt_connect_1", b"evt_connect_2")
    unknown = client.post("/api/webhook/stripe-provider-payments", content=other,
                          headers={"Stripe-Signature": _stripe_signature(other, "whsec_unrelated"),
                                   "Content-Type": "application/json"})
    assert unknown.status_code == 400
    assert len(db.provider_billing_events.rows) == 1


def test_webhook_is_idempotent_on_duplicate_event_id(monkeypatch):
    monkeypatch.delenv("STRIPE_PROVIDER_WEBHOOK_SECRET", raising=False)
    db = _FakeDB()
    db.provider_invoices.rows.append({"id": "pinv-1", "status": "open", "stripe_checkout_session_id": "cs_9", "amount_charged_cents": 30000, "currency": "USD"})
    client = _webhook_client(db)
    body = {
        "id": "evt_dup", "type": "checkout.session.completed",
        "data": {"object": {"id": "cs_9", "amount_total": 30000, "currency": "usd", "payment_status": "paid", "metadata": {"provider_invoice_id": "pinv-1"}, "payment_intent": "pi_1"}},
    }

    first = client.post("/api/webhook/stripe-provider-payments", json=body)
    assert first.status_code == 200
    assert first.json() == {"ok": True}

    second = client.post("/api/webhook/stripe-provider-payments", json=body)
    assert second.status_code == 200
    assert second.json() == {"ok": True, "duplicate": True}


def test_webhook_ledger_row_records_outcome_and_object(monkeypatch):
    """F-25-5 (27 Sep 2026): the provider ledger carries the processing record."""
    monkeypatch.delenv("STRIPE_PROVIDER_WEBHOOK_SECRET", raising=False)
    db = _FakeDB()
    db.provider_invoices.rows.append({"id": "pinv-1", "status": "open", "stripe_checkout_session_id": "cs_9", "amount_charged_cents": 30000, "currency": "USD"})
    client = _webhook_client(db)
    r = client.post("/api/webhook/stripe-provider-payments", json={
        "id": "evt_led", "type": "checkout.session.completed", "account": "acct_prov",
        "data": {"object": {"id": "cs_9", "object": "checkout.session", "amount_total": 30000, "currency": "usd", "payment_status": "paid",
                            "metadata": {"provider_invoice_id": "pinv-1"}, "payment_intent": "pi_1"}},
    })
    assert r.status_code == 200
    row = db.provider_billing_events.rows[0]
    assert row["processing_status"] == "ok" and row["summary"] == "invoice_paid pinv-1"
    assert row["resource_id"] == "pinv-1" and row["account"] == "acct_prov"
    assert row["object_id"] == "cs_9" and row["object_type"] == "checkout.session"


def test_webhook_failed_delivery_is_recorded_and_replayable(monkeypatch):
    monkeypatch.delenv("STRIPE_PROVIDER_WEBHOOK_SECRET", raising=False)
    from routes import service_provider_payments as module
    calls = {"n": 0}

    async def flaky(db, obj, request=None):
        calls["n"] += 1
        if calls["n"] == 1:
            raise ValueError("boom")

    monkeypatch.setattr(module.kyc, "apply_account_update", flaky)
    db = _FakeDB()
    client = _webhook_client(db)
    body = {"id": "evt_fail", "type": "account.updated", "data": {"object": {"id": "acct_1", "object": "account"}}}

    assert client.post("/api/webhook/stripe-provider-payments", json=body).status_code == 500
    row = db.provider_billing_events.rows[0]
    assert row["processing_status"] == "failed" and row["last_error_class"] == "ValueError"

    assert client.post("/api/webhook/stripe-provider-payments", json=body).json() == {"ok": True}
    assert row["processing_status"] == "ok" and row["retry_count"] == 1 and calls["n"] == 2

    assert client.post("/api/webhook/stripe-provider-payments", json=body).json() == {"ok": True, "duplicate": True}
    assert calls["n"] == 2 and len(db.provider_billing_events.rows) == 1


def _bank_invoice(**over):
    row = {"id": "pinv-ach", "status": "open", "owner_id": "owner-1", "provider_user_id": "vet-1", "provider_name": "Dr. Vet",
           "horse_id": "horse-1", "total": 300.0, "payment_rail": "bank_transfer", "settlement_status": "awaiting_authorization",
           "amount_charged_cents": 31164, "platform_service_fee_cents": 1164, "stripe_checkout_session_id": "cs_ach", "currency": "USD"}
    row.update(over)
    return row


def _session_event(event_id, event_type, invoice_id="pinv-ach", **obj):
    o = {"id": "cs_ach", "object": "checkout.session", "amount_total": 31164, "currency": "usd", "metadata": {"provider_invoice_id": invoice_id}, "payment_intent": "pi_ach"}
    o.update(obj)
    return {"id": event_id, "type": event_type, "data": {"object": o}}


def test_bank_transfer_completed_event_does_not_mark_the_invoice_paid(monkeypatch):
    monkeypatch.delenv("STRIPE_PROVIDER_WEBHOOK_SECRET", raising=False)
    db = _FakeDB()
    db.provider_invoices.rows.append(_bank_invoice())
    client = _webhook_client(db)
    r = client.post("/api/webhook/stripe-provider-payments", json=_session_event("evt_p1", "checkout.session.completed", payment_status="unpaid"))
    assert r.status_code == 200
    row = db.provider_invoices.rows[0]
    assert row["status"] == "open" and row["settlement_status"] == "processing" and row["authorized_at"]
    assert db.provider_billing_events.rows[0]["summary"] == "invoice_awaiting_settlement pinv-ach"


def test_async_payment_succeeded_marks_the_invoice_paid_and_settled(monkeypatch):
    monkeypatch.delenv("STRIPE_PROVIDER_WEBHOOK_SECRET", raising=False)
    db = _FakeDB()
    db.provider_invoices.rows.append(_bank_invoice(settlement_status="processing"))
    client = _webhook_client(db)
    r = client.post("/api/webhook/stripe-provider-payments", json=_session_event("evt_p2", "checkout.session.async_payment_succeeded", payment_status="paid"))
    assert r.status_code == 200
    row = db.provider_invoices.rows[0]
    assert row["status"] == "paid" and row["settlement_status"] == "settled" and row["settled_at"]
    assert db.provider_billing_events.rows[0]["summary"] == "invoice_paid pinv-ach"


def test_async_payment_failed_leaves_the_invoice_open_and_records_the_returned_fee(monkeypatch):
    monkeypatch.delenv("STRIPE_PROVIDER_WEBHOOK_SECRET", raising=False)
    db = _FakeDB()
    db.provider_invoices.rows.append(_bank_invoice(settlement_status="processing"))
    client = _webhook_client(db)
    r = client.post("/api/webhook/stripe-provider-payments", json=_session_event("evt_p3", "checkout.session.async_payment_failed", payment_status="unpaid"))
    assert r.status_code == 200
    row = db.provider_invoices.rows[0]
    assert row["status"] == "open" and row["settlement_status"] == "returned"
    assert row["returned_payment_fee_due_cents"] == 2500 and row["returned_payment_fee_status"] == "uncollected"
    note = db.notifications.rows[0]
    assert note["user_id"] == "owner-1" and note["event_type"] == "provider_invoice.payment_returned" and "$25.00" in note["summary"]


def test_card_completed_event_with_paid_status_still_marks_paid(monkeypatch):
    monkeypatch.delenv("STRIPE_PROVIDER_WEBHOOK_SECRET", raising=False)
    db = _FakeDB()
    db.provider_invoices.rows.append({"id": "pinv-card", "status": "open", "payment_rail": "card", "stripe_checkout_session_id": "cs_ach", "amount_charged_cents": 31164})
    client = _webhook_client(db)
    client.post("/api/webhook/stripe-provider-payments", json=_session_event("evt_p4", "checkout.session.completed", invoice_id="pinv-card", payment_status="paid"))
    row = db.provider_invoices.rows[0]
    assert row["status"] == "paid" and "settlement_status" not in row


@pytest.mark.parametrize('change', [{'id':'wrong-session'}, {'amount_total':1}, {'currency':'eur'}, {'payment_status':'unpaid'}])
def test_paid_provider_event_requires_exact_saved_quote(monkeypatch, change):
    monkeypatch.delenv('STRIPE_PROVIDER_WEBHOOK_SECRET', raising=False)
    db = _FakeDB()
    db.provider_invoices.rows.append(_bank_invoice(settlement_status='processing'))
    event = _session_event('evt_bad_quote', 'checkout.session.async_payment_succeeded', payment_status='paid')
    event['data']['object'].update(change)
    _webhook_client(db).post('/api/webhook/stripe-provider-payments', json=event)
    assert db.provider_invoices.rows[0]['status'] == 'open'
    assert db.provider_billing_events.rows[0]['processing_status'] == 'failed'


@pytest.mark.parametrize("cause", ["render_failed", "provider_refused"])
def test_an_invoice_notice_mail_not_sent_is_logged_per_recipient_by_id_never_by_address_or_name(monkeypatch, caplog,
                                                                                                cause):
    """FF-29-R007 PR 1 (lead, Q7): the mailer answers a template that fails to render as "error" instead of raising,
    so this caller logs each mail the mailer answered "error" itself, an ordinary provider refusal included, which it
    used to pass over silently. Ids only (lead's condition): no address and no name. On main a render failure raised
    one line for the whole notice and mailed nobody after it; a refusal logged nothing here."""
    import logging
    import mailer
    import resend
    from resend.exceptions import ResendError
    import routes.service_provider_payments as provider_routes
    db = _FakeDB()
    _horse_and_grant(db)
    db.users.rows += [
        {"id": "owner-1", "role": "horse_owner", "barn_id": "barn-1", "email": "olive.owner@example.com",
         "full_name": "Olive Owner", "minor_status": "adult"},
        {"id": "co-owner-2", "role": "horse_owner", "barn_id": "barn-1", "email": "cody.coowner@example.com",
         "full_name": "Cody Coowner", "minor_status": "adult"},
    ]

    async def resolve(*_a, **_k):
        return {"deliveries": [{"user_id": "owner-1", "address": "olive.owner@example.com"},
                               {"user_id": "co-owner-2", "address": "cody.coowner@example.com"}], "held": []}
    monkeypatch.setattr(provider_routes, "resolve_delivery_recipients", resolve)
    monkeypatch.setenv("RESEND_API_KEY", "re_test_placeholder")
    handed = []

    def provider(params):
        handed.append(params["to"])
        raise ResendError(422, "validation_error", "refused", "")
    monkeypatch.setattr(resend.Emails, "send", provider)
    if cause == "render_failed":
        real = mailer._load_template
        monkeypatch.setattr(mailer, "_load_template", lambda name: "<style>p { color: red }</style>"
                            if name == "provider_invoice_notice" else real(name))
    client, _ = _client(_provider(), db)
    with caplog.at_level(logging.INFO, logger="equinesync.provider_payments"):
        r = client.post("/api/service-provider/invoices", json={
            "horse_id": "horse-1", "items": [{"description": "Exam", "amount": 150}]})
    assert r.status_code == 200, r.text
    lines = [m.getMessage() for m in caplog.records
             if m.name == "equinesync.provider_payments" and "notice mail" in m.getMessage()]
    reason = "render_failed" if cause == "render_failed" else "send_failed"
    assert lines == [f"provider invoice notice mail failed invoice={r.json()['id']} stage=created recipient={uid} "
                     f"reason={reason}" for uid in ("owner-1", "co-owner-2")]
    assert not any(word in line for line in lines for word in ("@", "olive", "cody", "Olive", "Cody", "Vet", "Bella"))
    assert handed == ([] if cause == "render_failed" else [["olive.owner@example.com"], ["cody.coowner@example.com"]])

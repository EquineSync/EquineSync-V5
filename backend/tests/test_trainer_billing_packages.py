"""G1 trainer billing packages — package purchase, credit balance, and
per-lesson decrement (core/trainer_billing_packages.py,
routes/trainer_billing_packages.py, and the new
POST /lessons/{id}/complete in routes/operations.py).

Money model mirrors routes/service_provider_payments.py's provider payments
(same founder decision: real Stripe Connect, not bookkeeping tracking).

Package/payment unit cases use a fake DB and fake Stripe client. The nine
completion/reopen variants use actual normal auth and loopback Mongo transactions
through the shared PC05 fixture; no live Stripe or external network. Pricing and
payment mocks retain the pattern established by
test_stripe_test_mode_activation_proof.py and test_provider_payments.py.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any, Dict, List

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from privileged_session_support import proven_verdict  # noqa: E402  (P01-D: the verdict the auth layer attaches)

os.environ.setdefault("MONGO_URL", "mongodb://localhost:27017/test")
os.environ.setdefault("DB_NAME", "equinesync_test")

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

# Completion/reopen must exercise the real transaction boundary, never a fake
# session or production fallback. Other package/payment unit fixtures remain.
from tests.test_pc05_coverage_safety import api, ctx

from core import provider_payments as pp  # noqa: E402
from core import trainer_billing_packages as tbp  # noqa: E402
from routes.trainer_billing_packages import build_router as build_tbp_router  # noqa: E402
from routes.operations import build_router as build_operations_router  # noqa: E402
from core.minor_safety import (  # noqa: E402
    AUTHORITY_SCOPE_BILLING_PAYMENT,
    CONSENT_GRANTED,
    GUARDIAN_LINK_ACTIVE,
    WORKFLOW_PAYMENT,
    student_workflow_scope,
)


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
        if isinstance(expected, dict) and "$exists" in expected:
            if (actual is not None) != expected["$exists"]:
                return False
        elif isinstance(expected, dict) and "$in" in expected:
            if actual not in expected["$in"]:
                return False
        elif isinstance(expected, dict) and "$gt" in expected:
            if not (actual is not None and actual > expected["$gt"]):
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

    async def find_one(self, query, projection=None, sort=None, **kwargs):
        candidates = [row for row in self.rows if _matches(row, query or {})]
        if not candidates:
            return None
        if sort:
            field, direction = sort[0]
            candidates.sort(key=lambda row: str(_value(row, field) or ""), reverse=direction < 0)
        return _project(candidates[0], projection)

    def find(self, query=None, projection=None, **kwargs):
        return _Cursor([row for row in self.rows if _matches(row, query or {})], projection)

    async def insert_one(self, doc, **kwargs):
        self.rows.append(dict(doc))

    async def update_one(self, query, update, upsert=False, **kwargs):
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
            doc.update((update or {}).get("$setOnInsert", {}))  # as MongoDB does when the upsert inserts
            doc.update((update or {}).get("$set", {}))
            self.rows.append(doc)
        return type("UpdateResult", (), {"matched_count": 0})()


class _FakeSession:
    """A transaction stand-in: the lesson writes run their callback once (no concurrency in these tests)."""
    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def with_transaction(self, apply, **kwargs):
        return await apply(self)


class _FakeClient:
    async def start_session(self):
        return _FakeSession()


class _FakeDB:
    def __init__(self):
        self._collections: Dict[str, _Collection] = {}
        self.client = _FakeClient()

    async def create_collection(self, name, **kwargs):
        self._get(name)

    def _get(self, name: str) -> _Collection:
        if name not in self._collections:
            self._collections[name] = _Collection([])
        return self._collections[name]

    def __getattr__(self, name: str) -> _Collection:
        return self._get(name)

    def __getitem__(self, name: str) -> _Collection:
        return self._get(name)


class _FakeStripeObj(dict):
    def to_dict(self):
        return dict(self)


class _FakeStripeClient:
    def __init__(self, calls, session_payment_status="paid", intent_status="succeeded", session_status="complete",
                 intent_error=None):
        self.calls = calls
        self.intent_error = intent_error  # the PaymentIntent's own last_payment_error (#1655)
        self.v1 = self
        self.session_payment_status = session_payment_status
        self.intent_status = intent_status
        # Stripe always reports a Session's own status: "open", "complete" or "expired" (#1655).
        self.session_status = session_status
        self.accounts = type("Accounts", (), {"create": self._account_create})()
        self.account_links = type("AccountLinks", (), {"create": self._link_create})()
        self.checkout = type("Checkout", (), {"sessions": type("Sessions", (), {"create": self._checkout_create, "retrieve": self._checkout_retrieve})()})()

    def _checkout_retrieve(self, session_id, params=None):
        self.calls.append({"kind": "checkout_session_retrieve", "id": session_id})
        return _FakeStripeObj({"id": session_id, "object": "checkout.session", "status": self.session_status,
                               "payment_status": self.session_payment_status,
                               "amount_total": 40000, "currency": "usd",  # as _bank_purchase stores it
                               "payment_intent": "pi_resync", "metadata": {"trainer_package_purchase_id": "tpp-stuck"}, "livemode": False})

    def _account_create(self, params):
        self.calls.append({"kind": "account", "params": params})
        return _FakeStripeObj({"id": "acct_trainer_1", "charges_enabled": False, "payouts_enabled": False})

    def _link_create(self, params):
        self.calls.append({"kind": "account_link", "params": params})
        return _FakeStripeObj({"url": "https://connect.stripe.com/setup/trainer_test"})

    def _checkout_create(self, params, options=None):
        self.calls.append({"kind": "checkout_session", "params": params, "options": options})
        return _FakeStripeObj({"id": "cs_test_trainer_1", "url": "https://checkout.stripe.com/c/test_trainer"})

    # Refunds (FD-2026-09-27-37 slice three): refunds.create, the PaymentIntent
    # retrieve that finds the transfer, and transfers.reversals.create.
    @property
    def refunds(self):
        return type("Refunds", (), {"create": self._refund_create})()

    @property
    def payment_intents(self):
        return type("PaymentIntents", (), {"retrieve": self._intent_retrieve})()

    @property
    def transfers(self):
        return type("Transfers", (), {"reversals": type("Reversals", (), {"create": self._reversal_create})()})()

    def _refund_create(self, params, options=None):
        self.calls.append({"kind": "refund", "params": params})
        return _FakeStripeObj({"id": "re_test_1", "status": "succeeded", "amount": params.get("amount"),
                               "currency": "usd", "payment_intent": params.get("payment_intent")})

    def _intent_retrieve(self, intent_id, params=None):
        self.calls.append({"kind": "payment_intent_retrieve", "id": intent_id, "params": params})
        return _FakeStripeObj({"id": intent_id, "status": self.intent_status, "latest_charge": {"id": "ch_1", "transfer": "tr_1"},
                               **({"last_payment_error": self.intent_error} if self.intent_error else {})})

    def _reversal_create(self, transfer_id, params=None, options=None):
        self.calls.append({"kind": "transfer_reversal", "transfer": transfer_id, "params": params})
        return _FakeStripeObj({"id": "trr_test_1", "amount": (params or {}).get("amount"),
                               "currency": "usd", "transfer": transfer_id})


def _client(user: Dict[str, Any], db: _FakeDB | None = None):
    fake_db = db or _FakeDB()

    async def get_current_user():
        return dict(user)

    app = FastAPI()
    app.include_router(build_tbp_router(db=fake_db, get_current_user=get_current_user), prefix="/api")
    return TestClient(app), fake_db


def _trainer(**overrides):
    row = {"id": "trainer-1", "role": "trainer", "barn_id": "barn-1", "email": "trainer@example.com", "full_name": "Coach T"}
    row.update(overrides)
    return row


def _owner(**overrides):
    row = {"id": "owner-1", "role": "horse_owner", "barn_id": "barn-1"}
    row.update(overrides)
    return row


def _package_row(**overrides):
    row = {
        "id": "tpkg-1", "barn_id": "barn-1", "trainer_user_id": "trainer-1",
        "trainer_name": "Coach T", "name": "10-Lesson Package", "price": 500.0,
        "lesson_credits": 10, "active": True,
    }
    row.update(overrides)
    return row


# FF-33-R005 (#1614): an event changes a purchase only as that purchase's own payment. A hand-made purchase
# row carries the Session and amount the purchase route stores, and an event what Stripe sends for it.
_SAVED_SESSION = {"stripe_checkout_session_id": "cs_1", "amount_cents": 50000}
_PAID_SESSION = {"id": "cs_1", "amount_total": 50000, "currency": "usd", "payment_status": "paid"}


def _paid_session_of(purchase: Dict[str, Any]) -> Dict[str, Any]:
    """The paid Checkout Session Stripe reports for a purchase the purchase route made."""
    return {"id": purchase["stripe_checkout_session_id"], "amount_total": purchase["amount_cents"],
            "currency": "usd", "payment_status": "paid"}


# ---------------------------------------------------------------------------
# Pure helpers
# ---------------------------------------------------------------------------

def test_platform_fee_cents_is_no_longer_defined_here():
    # D1: the fee policy's "Applies To" section names trainers alongside
    # other providers, so this module no longer keeps its own independent
    # commission math -- routes/trainer_billing_packages.py calls the
    # shared core.provider_payments.platform_fee_cents() instead. This
    # test exists to make that removal explicit rather than accidental.
    assert not hasattr(tbp, "platform_fee_cents")


def test_platform_service_fee_rounds_up_to_the_cent():
    """Terms clause 2.5 (FD-2026-09-27-37): 7% of proceeds in whole cents,
    rounded up, no cap."""
    assert tbp.platform_service_fee_cents(15000) == 1050      # $150.00 -> $10.50
    assert tbp.platform_service_fee_cents(100) == 7            # $1.00 -> $0.07
    assert tbp.platform_service_fee_cents(1001) == 71          # $10.01 -> 70.07c rounds UP to 71c
    assert tbp.platform_service_fee_cents(1) == 1              # never rounds to zero
    assert tbp.platform_service_fee_cents(150000) == 10500     # $1,500 -> $105.00, no cap
    assert tbp.platform_service_fee_cents(0) == 0


def test_package_pricing_applies_the_two_dollar_minimum_fee():
    """FD-2026-09-28-39 decision 2: fee is 7% rounded up or $2.00, whichever is greater."""
    assert tbp.package_pricing(1000)["platform_service_fee_cents"] == 200      # 7% would be 70c
    assert tbp.package_pricing(1000)["package_price_cents"] == 1200
    assert tbp.package_pricing(2857)["platform_service_fee_cents"] == 200      # 7% = 199.99c rounds up to 200
    assert tbp.package_pricing(2858)["platform_service_fee_cents"] == 201
    assert tbp.package_pricing(15000)["platform_service_fee_cents"] == 1050
    assert tbp.package_pricing(0)["platform_service_fee_cents"] == 0


def test_package_pricing_derives_price_and_ach_figures():
    pricing = tbp.package_pricing(15000)
    assert pricing["package_price_cents"] == 16050
    assert pricing["platform_service_fee_bps"] == 700
    assert pricing["ach_discount_cents"] == 321       # 2% of $160.50, rounded down
    assert pricing["ach_price_cents"] == 15729
    # The discount comes out of the fee only and never takes it below the $2.00 minimum.
    for proceeds in (1000, 1001, 2857, 15000, 62500, 150000):
        p = tbp.package_pricing(proceeds)
        assert p["platform_service_fee_cents"] - p["ach_discount_cents"] >= 200


def test_zero_saving_rule_when_the_minimum_fee_binds():
    """FD-2026-09-28-39: at $10 proceeds the fee is the $2.00 minimum; a 24c
    discount would take it below, so there is no discount and both rails price
    the same. At $150 the discount applies in full."""
    small = tbp.package_pricing(1000)
    assert small["platform_service_fee_cents"] == 200 and small["ach_discount_cents"] == 0
    assert small["ach_price_cents"] == small["package_price_cents"] == 1200
    bank = tbp.charge_for_rail(small, "bank_transfer")
    assert bank["amount_cents"] == 1200 and bank["application_fee_cents"] == 200 and bank["discount_cents"] == 0
    big = tbp.package_pricing(15000)
    assert big["ach_discount_cents"] == 321 and big["ach_price_cents"] == 15729


def test_with_pricing_reads_legacy_price_as_proceeds():
    """FD-2026-09-27-37 decision 5: a package stored before the change keeps
    its float `price`, which is the trainer's proceeds; every reader sees the
    derived Package Price."""
    legacy = {"id": "tpkg-old", "name": "Consult", "price": 1.0, "lesson_credits": 1}
    out = tbp.with_pricing(legacy)
    assert out["trainer_proceeds_cents"] == 100
    # FD-2026-09-28-39: the $2.00 minimum fee applies below about $28.57 of proceeds.
    assert out["platform_service_fee_cents"] == 200
    assert out["package_price_cents"] == 300
    assert out["price"] == 3.0
    assert legacy["price"] == 1.0  # input untouched

    stored = {"id": "tpkg-new", "price": 160.5, "trainer_proceeds_cents": 15000, "lesson_credits": 1}
    assert tbp.with_pricing(stored)["package_price_cents"] == 16050


def test_platform_fee_uses_shared_provider_payments_schedule():
    # Same $40-cap/1.5%-standard/tier math as provider invoices (D1).
    assert pp.platform_fee_cents(50000) == 750  # 1.5% of $500.00
    assert pp.platform_fee_cents(50000, tier="pro") == 500  # 1.0%
    assert pp.platform_fee_cents(1_000_000) == pp.MAX_FEE_CENTS  # $40 cap


def test_total_cents():
    assert tbp.total_cents(499.99) == 49999


# ---------------------------------------------------------------------------
# Connect onboarding
# ---------------------------------------------------------------------------

def test_onboarding_requires_trainer_role():
    client, _ = _client({"id": "u", "role": "horse_owner"})
    r = client.post("/api/trainer/connect/onboarding-link")
    assert r.status_code == 403


class _RefusingStripeClient(_FakeStripeClient):
    """Stripe refuses account creation when the live account is not a Connect platform."""
    def _account_create(self, params):
        import stripe
        self.calls.append({"kind": "account_refused"})
        raise stripe.StripeError("Your account cannot currently make live charges" )


def test_onboarding_creates_account_and_link(monkeypatch):
    monkeypatch.setenv("STRIPE_API_KEY", "sk_test_trainer_proof")
    calls: List[Dict[str, Any]] = []
    monkeypatch.setattr("routes.trainer_billing_packages.stripe_client", lambda api_key=None: _FakeStripeClient(calls))
    db = _FakeDB()
    db.users.rows.append(_trainer())
    client, _ = _client(_trainer(), db)

    r = client.post("/api/trainer/connect/onboarding-link")

    assert r.status_code == 200, r.text
    assert r.json()["url"] == "https://connect.stripe.com/setup/trainer_test"
    assert [c["kind"] for c in calls] == ["account", "account_link"]
    assert db.users.rows[0]["stripe_connect_account_id"] == "acct_trainer_1"
    # D4 (Legal-Payee Principle): defaults to "individual" when not specified.
    assert calls[0]["params"] == {
        "type": "express", "email": "trainer@example.com", "business_type": "individual",
        "metadata": {"equinesync_user_id": "trainer-1"},
        "capabilities": {"transfers": {"requested": True}},
    }
    assert db.users.rows[0]["stripe_connect_business_type"] == "individual"


def test_onboarding_fails_closed_when_connect_platform_is_not_enabled(monkeypatch):
    """Stripe rejects accounts.create until the platform is enabled for Connect
    (cutover plan 4.2). The route answers 503 with a disclosure-safe message and
    writes no Connect fields, instead of a bare 500 with the Stripe text."""
    monkeypatch.setenv("STRIPE_API_KEY", "sk_test_trainer_proof")
    calls: List[Dict[str, Any]] = []
    monkeypatch.setattr("routes.trainer_billing_packages.stripe_client", lambda api_key=None: _RefusingStripeClient(calls))
    db = _FakeDB()
    db.users.rows.append(_trainer())
    client, _ = _client(_trainer(), db)

    r = client.post("/api/trainer/connect/onboarding-link")
    assert r.status_code == 503, r.text
    assert "Stripe Connect platform" in r.json()["detail"]
    assert calls == [{"kind": "account_refused"}]
    stored = [row for coll in (getattr(db, "users", None), getattr(db, "barns", None)) if coll for row in coll.rows]
    assert all(not row.get("stripe_connect_account_id") for row in stored)


def test_onboarding_accepts_company_business_type(monkeypatch):
    monkeypatch.setenv("STRIPE_API_KEY", "sk_test_trainer_proof")
    calls: List[Dict[str, Any]] = []
    monkeypatch.setattr("routes.trainer_billing_packages.stripe_client", lambda api_key=None: _FakeStripeClient(calls))
    db = _FakeDB()
    db.users.rows.append(_trainer())
    client, _ = _client(_trainer(), db)

    r = client.post("/api/trainer/connect/onboarding-link", json={"business_type": "company"})

    assert r.status_code == 200, r.text
    assert calls[0]["params"]["business_type"] == "company"
    assert calls[0]["params"]["capabilities"] == {"transfers": {"requested": True}}
    assert db.users.rows[0]["stripe_connect_business_type"] == "company"


def test_onboarding_existing_account_only_creates_link(monkeypatch):
    """Do not replace or silently change an existing account's capabilities."""
    monkeypatch.setenv("STRIPE_API_KEY", "sk_test_trainer_proof")
    calls: List[Dict[str, Any]] = []
    monkeypatch.setattr("routes.trainer_billing_packages.stripe_client", lambda api_key=None: _FakeStripeClient(calls))
    db = _FakeDB()
    trainer = _trainer(stripe_connect_account_id="acct_existing", stripe_connect_business_type="company")
    db.users.rows.append(dict(trainer))
    client, _ = _client(trainer, db)

    response = client.post("/api/trainer/connect/onboarding-link")

    assert response.status_code == 200, response.text
    assert [call["kind"] for call in calls] == ["account_link"]
    assert calls[0]["params"]["account"] == "acct_existing"
    assert db.users.rows[0] == trainer


def test_live_onboarding_requires_founder_readiness(monkeypatch):
    monkeypatch.setenv("STRIPE_API_KEY", "rk_live_trainer_proof")
    monkeypatch.delenv("STRIPE_LIVE_TRAINER_PACKAGES_ENABLED", raising=False)
    calls: List[Dict[str, Any]] = []
    monkeypatch.setattr("routes.trainer_billing_packages.stripe_client", lambda api_key=None: _FakeStripeClient(calls))
    db = _FakeDB()
    db.users.rows.append(_trainer())
    client, _ = _client(_trainer(), db)

    r = client.post("/api/trainer/connect/onboarding-link")
    assert r.status_code == 503, r.text
    assert calls == []


def test_connect_status_not_started_by_default():
    client, _ = _client(_trainer())
    r = client.get("/api/trainer/connect/status")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == (tbp.CONNECT_STATUS_NOT_STARTED if hasattr(tbp, "CONNECT_STATUS_NOT_STARTED") else "not_started")
    assert body["stripe_connect_account_id"] is None
    # KYC-1 (8 Sep 2026): the status endpoint also carries payout eligibility.
    assert body["payout_eligibility"]["status"] == "not_started"
    assert body["payout_eligibility"]["next_action"] == "start_onboarding"


# ---------------------------------------------------------------------------
# Package offerings
# ---------------------------------------------------------------------------

def test_create_package_requires_trainer_role():
    client, _ = _client(_owner())
    r = client.post("/api/trainer/packages", json={"name": "Pkg", "price": 100, "lesson_credits": 5})
    assert r.status_code == 403


def test_create_and_list_package():
    client, db = _client(_trainer())
    r = client.post("/api/trainer/packages", json={
        "name": "10-Lesson Package", "trainer_proceeds_cents": 50000, "lesson_credits": 10,
    })
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["trainer_user_id"] == "trainer-1"
    assert body["active"] is True
    # FD-2026-09-27-37: proceeds stored in cents, fee and Package Price derived.
    assert body["trainer_proceeds_cents"] == 50000
    assert body["platform_service_fee_cents"] == 3500
    assert body["package_price_cents"] == 53500
    assert body["price"] == 535.0
    stored = db.trainer_packages.rows[0]
    assert stored["trainer_proceeds_cents"] == 50000 and stored["price"] == 535.0
    assert stored["pricing_version"] == "fd37-fee-inclusive"

    listed = client.get("/api/trainer/packages")
    assert listed.status_code == 200
    assert len(listed.json()) == 1
    assert listed.json()[0]["package_price_cents"] == 53500


def test_create_package_accepts_legacy_price_as_proceeds():
    client, db = _client(_trainer())
    r = client.post("/api/trainer/packages", json={"name": "Pkg", "price": 100, "lesson_credits": 5})
    assert r.status_code == 200, r.text
    assert r.json()["trainer_proceeds_cents"] == 10000
    assert r.json()["package_price_cents"] == 10700


def test_create_package_enforces_the_ten_dollar_floor():
    """FD-2026-09-27-37 decision 6: minimum Trainer Proceeds $10.00."""
    client, db = _client(_trainer())
    r = client.post("/api/trainer/packages", json={"name": "Tiny", "trainer_proceeds_cents": 999, "lesson_credits": 1})
    assert r.status_code == 422
    assert "$10.00" in r.json()["detail"]
    assert db.trainer_packages.rows == []
    ok = client.post("/api/trainer/packages", json={"name": "Floor", "trainer_proceeds_cents": 1000, "lesson_credits": 1})
    assert ok.status_code == 200 and ok.json()["package_price_cents"] == 1200  # $10 + the $2.00 minimum fee


def test_create_package_requires_a_proceeds_figure():
    client, _ = _client(_trainer())
    r = client.post("/api/trainer/packages", json={"name": "Pkg", "lesson_credits": 5})
    assert r.status_code == 422


def test_owner_browse_shows_the_derived_package_price_for_legacy_rows():
    db = _FakeDB()
    db.trainer_packages.rows.append(_package_row(id="legacy-1", price=1.0))
    client, _ = _client(_owner(), db)
    row = client.get("/api/trainer-packages").json()[0]
    assert row["price"] == 3.0 and row["package_price_cents"] == 300
    assert row["trainer_proceeds_cents"] == 100 and row["platform_service_fee_cents"] == 200


def test_owner_can_browse_active_packages_only():
    db = _FakeDB()
    db.trainer_packages.rows.append(_package_row(id="active-1", active=True))
    db.trainer_packages.rows.append(_package_row(id="inactive-1", active=False))
    client, _ = _client(_owner(), db)

    r = client.get("/api/trainer-packages")
    assert r.status_code == 200
    ids = [row["id"] for row in r.json()]
    assert ids == ["active-1"]


# ---------------------------------------------------------------------------
# Purchase / checkout
# ---------------------------------------------------------------------------

def test_purchase_requires_trainer_onboarded():
    db = _FakeDB()
    db.trainer_packages.rows.append(_package_row())
    db.riders.rows.append({"id": "rider-1", "barn_id": "barn-1", "full_name": "Sam Rider", "minor_status": "adult", "account_user_id": "owner-1"})
    db.users.rows.append(_trainer())  # no connect account
    client, _ = _client(_owner(), db)

    r = client.post("/api/trainer-packages/tpkg-1/purchase", json={"rider_id": "rider-1"})
    assert r.status_code == 409


def test_purchase_creates_destination_charge_session(monkeypatch):
    monkeypatch.setenv("STRIPE_API_KEY", "sk_test_trainer_proof")
    calls: List[Dict[str, Any]] = []
    monkeypatch.setattr("routes.trainer_billing_packages.stripe_client", lambda api_key=None: _FakeStripeClient(calls))
    db = _FakeDB()
    db.trainer_packages.rows.append(_package_row())
    db.riders.rows.append({"id": "rider-1", "barn_id": "barn-1", "full_name": "Sam Rider", "minor_status": "adult", "account_user_id": "owner-1"})
    db.users.rows.append(_trainer(stripe_connect_account_id="acct_1", stripe_connect_status="active"))
    client, _ = _client(_owner(), db)

    r = client.post("/api/trainer-packages/tpkg-1/purchase", json={"rider_id": "rider-1"})

    assert r.status_code == 200, r.text
    assert r.json()["url"] == "https://checkout.stripe.com/c/test_trainer"
    assert calls[0]["kind"] == "checkout_session"
    params = calls[0]["params"]
    # FD-2026-09-27-36/-37: the legacy stored price ($500) is the trainer's
    # proceeds; the buyer pays the derived Package Price ($535.00) as one
    # line, and the 7% fee is the application fee, so the trainer nets $500.
    assert params["line_items"][0]["price_data"]["unit_amount"] == 53500
    assert len(params["line_items"]) == 1
    assert params["payment_intent_data"]["application_fee_amount"] == 3500
    assert params["payment_intent_data"]["transfer_data"]["destination"] == "acct_1"
    purchase = db.trainer_package_purchases.rows[0]
    assert purchase["status"] == "pending"
    assert purchase["rider_id"] == "rider-1"
    assert purchase["lesson_credits_total"] == 10
    assert purchase["price"] == 535.0 and purchase["package_price_cents"] == 53500
    assert purchase["trainer_proceeds_cents"] == 50000 and purchase["platform_service_fee_cents"] == 3500
    assert purchase["payment_rail"] == "card"


def test_purchase_ignores_provider_billing_tier(monkeypatch):
    """The provider tier schedule (1.0% for pro, $40 cap) no longer applies
    to trainer packages; the fee is 7% of proceeds whatever the trainer's
    provider tier says (FD-2026-09-27-36)."""
    monkeypatch.setenv("STRIPE_API_KEY", "sk_test_trainer_proof")
    calls: List[Dict[str, Any]] = []
    monkeypatch.setattr("routes.trainer_billing_packages.stripe_client", lambda api_key=None: _FakeStripeClient(calls))
    db = _FakeDB()
    db.trainer_packages.rows.append(_package_row())
    db.riders.rows.append({"id": "rider-1", "barn_id": "barn-1", "full_name": "Sam Rider", "minor_status": "adult", "account_user_id": "owner-1"})
    db.users.rows.append(_trainer(
        stripe_connect_account_id="acct_1", stripe_connect_status="active",
        provider_billing_tier="pro",
    ))
    client, _ = _client(_owner(), db)

    r = client.post("/api/trainer-packages/tpkg-1/purchase", json={"rider_id": "rider-1"})

    assert r.status_code == 200, r.text
    params = calls[0]["params"]
    assert params["payment_intent_data"]["application_fee_amount"] == 3500


def test_purchase_charges_stored_proceeds_when_present(monkeypatch):
    """A package written under the new shape charges from its stored cents,
    not from the float `price`."""
    monkeypatch.setenv("STRIPE_API_KEY", "sk_test_trainer_proof")
    calls: List[Dict[str, Any]] = []
    monkeypatch.setattr("routes.trainer_billing_packages.stripe_client", lambda api_key=None: _FakeStripeClient(calls))
    db = _FakeDB()
    db.trainer_packages.rows.append(_package_row(price=160.50, trainer_proceeds_cents=15000, package_price_cents=16050, platform_service_fee_cents=1050))
    db.riders.rows.append({"id": "rider-1", "barn_id": "barn-1", "full_name": "Sam Rider", "minor_status": "adult", "account_user_id": "owner-1"})
    db.users.rows.append(_trainer(stripe_connect_account_id="acct_1", stripe_connect_status="active"))
    client, _ = _client(_owner(), db)

    r = client.post("/api/trainer-packages/tpkg-1/purchase", json={"rider_id": "rider-1"})
    assert r.status_code == 200, r.text
    params = calls[0]["params"]
    assert params["line_items"][0]["price_data"]["unit_amount"] == 16050
    assert params["payment_intent_data"]["application_fee_amount"] == 1050


def _purchase_db():
    db = _FakeDB()
    db.trainer_packages.rows.append(_package_row(price=150.0))  # legacy price = proceeds $150
    db.riders.rows.append({"id": "rider-1", "barn_id": "barn-1", "full_name": "Sam Rider", "minor_status": "adult", "account_user_id": "owner-1"})
    db.users.rows.append(_trainer(stripe_connect_account_id="acct_1", stripe_connect_status="active"))
    return db


def test_payment_options_offers_card_only_until_the_ach_flag_is_on(monkeypatch):
    monkeypatch.setenv("STRIPE_API_KEY", "sk_live_x")
    monkeypatch.delenv("STRIPE_LIVE_TRAINER_PACKAGE_ACH_ENABLED", raising=False)
    client, _ = _client(_owner())
    assert [r["rail"] for r in client.get("/api/trainer-packages/payment-options").json()["rails"]] == ["card"]

    monkeypatch.setenv("STRIPE_LIVE_TRAINER_PACKAGE_ACH_ENABLED", "true")
    rails = client.get("/api/trainer-packages/payment-options").json()["rails"]
    bank = next(r for r in rails if r["rail"] == "bank_transfer")
    assert bank["discount_bps"] == 200 and bank["settlement_business_days"] == 4
    assert bank["returned_payment_fee_cents"] == 2500


def test_card_purchase_restricts_the_session_to_card(monkeypatch):
    monkeypatch.setenv("STRIPE_API_KEY", "sk_test_trainer_proof")
    calls: List[Dict[str, Any]] = []
    monkeypatch.setattr("routes.trainer_billing_packages.stripe_client", lambda api_key=None: _FakeStripeClient(calls))
    client, db = _client(_owner(), _purchase_db())
    r = client.post("/api/trainer-packages/tpkg-1/purchase", json={"rider_id": "rider-1"})
    assert r.status_code == 200, r.text
    params = calls[0]["params"]
    assert params["payment_method_types"] == ["card"]
    assert params["line_items"][0]["price_data"]["unit_amount"] == 16050
    assert params["payment_intent_data"]["application_fee_amount"] == 1050
    assert "custom_text" not in params and "payment_method_options" not in params
    purchase = db.trainer_package_purchases.rows[0]
    assert purchase["payment_rail"] == "card" and purchase["discount_cents"] == 0
    assert purchase["settlement_status"] is None


def test_bank_transfer_purchase_prices_the_discount_out_of_the_fee(monkeypatch):
    """FD-2026-09-27-37 clauses 2.9, 3.2, 3.6, 7.1: the rail is chosen before
    the Session exists; the buyer pays 2% less, the trainer's proceeds are
    unchanged, and the settlement wait and returned-payment fee are shown
    beside the authorisation."""
    monkeypatch.setenv("STRIPE_API_KEY", "sk_test_trainer_proof")
    calls: List[Dict[str, Any]] = []
    monkeypatch.setattr("routes.trainer_billing_packages.stripe_client", lambda api_key=None: _FakeStripeClient(calls))
    client, db = _client(_owner(), _purchase_db())
    r = client.post("/api/trainer-packages/tpkg-1/purchase", json={"rider_id": "rider-1", "payment_rail": "bank_transfer"})
    assert r.status_code == 200, r.text
    params = calls[0]["params"]
    assert params["payment_method_types"] == ["us_bank_account"]
    assert params["line_items"][0]["price_data"]["unit_amount"] == 15729   # $160.50 less $3.21
    assert params["payment_intent_data"]["application_fee_amount"] == 729   # $10.50 less $3.21; trainer still nets $150.00
    assert 15729 - 729 == 15000
    msg = params["custom_text"]["submit"]["message"]
    assert "4 business days" in msg and "$25.00" in msg
    assert params["payment_method_options"] == {"us_bank_account": {"verification_method": "instant"}}  # F-26-7
    purchase = db.trainer_package_purchases.rows[0]
    assert purchase["payment_rail"] == "bank_transfer" and purchase["discount_cents"] == 321
    assert purchase["amount_cents"] == 15729 and purchase["package_price_cents"] == 16050
    assert purchase["settlement_status"] == "awaiting_authorization" and purchase["status"] == "pending"


def test_bank_transfer_refused_when_its_live_flag_is_off(monkeypatch):
    monkeypatch.setenv("STRIPE_API_KEY", "sk_live_trainer")
    monkeypatch.setenv("STRIPE_LIVE_TRAINER_PACKAGES_ENABLED", "true")
    monkeypatch.delenv("STRIPE_LIVE_TRAINER_PACKAGE_ACH_ENABLED", raising=False)
    calls: List[Dict[str, Any]] = []
    monkeypatch.setattr("routes.trainer_billing_packages.stripe_client", lambda api_key=None: _FakeStripeClient(calls))
    client, db = _client(_owner(), _purchase_db())
    r = client.post("/api/trainer-packages/tpkg-1/purchase", json={"rider_id": "rider-1", "payment_rail": "bank_transfer"})
    assert r.status_code == 409
    assert calls == [] and db.trainer_package_purchases.rows == []


def test_purchase_rejects_an_unknown_rail():
    client, _ = _client(_owner(), _purchase_db())
    r = client.post("/api/trainer-packages/tpkg-1/purchase", json={"rider_id": "rider-1", "payment_rail": "cheque"})
    assert r.status_code == 422


def test_purchase_404_for_unknown_rider():
    db = _FakeDB()
    db.trainer_packages.rows.append(_package_row())
    db.users.rows.append(_trainer(stripe_connect_account_id="acct_1", stripe_connect_status="active"))
    client, _ = _client(_owner(), db)

    r = client.post("/api/trainer-packages/tpkg-1/purchase", json={"rider_id": "no-such-rider"})
    assert r.status_code == 404


def test_owner_sees_only_their_own_purchases():
    db = _FakeDB()
    for oid in ("owner-1", "owner-2"):
        db.trainer_package_purchases.rows.append({
            "id": f"tpp-{oid}", "barn_id": "barn-1", "purchased_by_user_id": oid,
            "rider_id": "rider-1", "trainer_user_id": "trainer-1", "status": "active",
        })
    client, _ = _client(_owner(id="owner-1"), db)

    r = client.get("/api/trainer-package-purchases")
    assert [row["id"] for row in r.json()] == ["tpp-owner-1"]
    assert r.json()[0]["barn_timezone"] == "America/New_York"  # with no barn to read, the default


def test_a_family_reads_its_purchases_with_the_barns_zone():
    db = _FakeDB()
    db.barns.rows.append({"id": "barn-1", "timezone": "America/Denver"})
    db.trainer_package_purchases.rows.append({"id": "tpp-1", "barn_id": "barn-1", "purchased_by_user_id": "owner-1",
                                              "rider_id": "rider-1", "trainer_user_id": "trainer-1", "status": "active"})
    client, _ = _client(_owner(id="owner-1"), db)
    assert client.get("/api/trainer-package-purchases").json()[0]["barn_timezone"] == "America/Denver"


# ---------------------------------------------------------------------------
# Webhook
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# Guardian/minor payment guard on purchase (closes the deferral flagged in
# the first slice). Same rules the other guarded money paths lock down:
# unknown age fails closed, a minor needs a verified guardian link with
# BILLING_PAYMENT authority plus a granted WORKFLOW_PAYMENT consent for the
# exact scope, and a blocked purchase must leave no Stripe session and no
# purchase row behind.
# ---------------------------------------------------------------------------

def _guard_setup(monkeypatch):
    monkeypatch.setenv("STRIPE_API_KEY", "sk_test_trainer_proof")
    calls: List[Dict[str, Any]] = []
    monkeypatch.setattr("routes.trainer_billing_packages.stripe_client", lambda api_key=None: _FakeStripeClient(calls))
    db = _FakeDB()
    db.trainer_packages.rows.append(_package_row())
    db.users.rows.append(_trainer(stripe_connect_account_id="acct_1", stripe_connect_status="active"))
    return calls, db


def test_purchase_unknown_rider_age_fails_closed(monkeypatch):
    calls, db = _guard_setup(monkeypatch)
    db.riders.rows.append({"id": "rider-1", "barn_id": "barn-1", "full_name": "Sam Rider"})  # no age/status
    # Bought at the desk by a manager, who may buy for any rider in the barn
    # (F-25-6); the guardian guard still fails closed.
    client, _ = _client(_owner(id="mgr-1", role="barn_manager"), db)

    r = client.post("/api/trainer-packages/tpkg-1/purchase", json={"rider_id": "rider-1"})

    assert r.status_code == 403, r.text
    assert calls == []  # never reached Stripe
    assert db.trainer_package_purchases.rows == []  # nothing written


def test_purchase_for_minor_without_guardian_consent_is_blocked(monkeypatch):
    calls, db = _guard_setup(monkeypatch)
    db.riders.rows.append({"id": "rider-1", "barn_id": "barn-1", "full_name": "Kid Rider", "minor_status": "minor_13_to_17"})
    # Bought at the desk by a manager, who may buy for any rider in the barn
    # (F-25-6); the guardian guard still fails closed.
    client, _ = _client(_owner(id="mgr-1", role="barn_manager"), db)

    r = client.post("/api/trainer-packages/tpkg-1/purchase", json={"rider_id": "rider-1"})

    assert r.status_code == 403, r.text
    assert calls == []
    assert db.trainer_package_purchases.rows == []


def test_purchase_for_minor_with_verified_guardian_consent_proceeds(monkeypatch):
    calls, db = _guard_setup(monkeypatch)
    # Rider is linked to a student profile; the buying owner is that student's
    # verified guardian with BILLING_PAYMENT authority and a granted payment
    # consent for exactly the scope the guard derives for this student.
    db.riders.rows.append({"id": "rider-1", "barn_id": "barn-1", "full_name": "Kid Rider", "student_profile_id": "student_1"})
    db.student_profiles.rows.append({"id": "student_1", "barn_id": "barn-1", "minor_status": "minor_13_to_17"})
    scope = student_workflow_scope("student_1", WORKFLOW_PAYMENT)
    db.guardian_links.rows.append({
        "id": "link_1", "barn_id": "barn-1", "student_profile_id": "student_1",
        "guardian_user_id": "owner-1", "status": GUARDIAN_LINK_ACTIVE,
        "authority_scopes": [AUTHORITY_SCOPE_BILLING_PAYMENT], "version": 1,
    })
    db.guardian_workflow_consents.rows.append({
        "id": "consent_1", "barn_id": "barn-1", "student_profile_id": "student_1",
        "guardian_user_id": "owner-1", "workflow": WORKFLOW_PAYMENT,
        "scope_reference": scope, "policy_version": "billing-payment-v1",
        "status": CONSENT_GRANTED, "version": 1,
    })
    client, _ = _client(_owner(), db)

    r = client.post("/api/trainer-packages/tpkg-1/purchase", json={"rider_id": "rider-1"})

    assert r.status_code == 200, r.text
    assert calls[0]["kind"] == "checkout_session"
    purchase = db.trainer_package_purchases.rows[0]
    assert purchase["guardian_guard_scope_reference"] == scope
    assert purchase["guardian_guard_policy_version"] == "billing-payment-v1"
    assert purchase["guardian_guard_state_token"]  # issued by the gate, persisted for later steps


def test_purchase_adult_rider_needs_no_guardian_rows(monkeypatch):
    calls, db = _guard_setup(monkeypatch)
    db.riders.rows.append({"id": "rider-1", "barn_id": "barn-1", "full_name": "Sam Rider", "age": 34, "account_user_id": "owner-1"})
    client, _ = _client(_owner(), db)

    r = client.post("/api/trainer-packages/tpkg-1/purchase", json={"rider_id": "rider-1"})

    assert r.status_code == 200, r.text
    assert calls[0]["kind"] == "checkout_session"
    purchase = db.trainer_package_purchases.rows[0]
    # No minor involved: scope falls back to the purchase itself.
    assert purchase["guardian_guard_scope_reference"] == f"trainer_package_purchase:{purchase['id']}"


def _webhook_client(db: _FakeDB):
    async def get_current_user():
        return {}

    app = FastAPI()
    app.include_router(build_tbp_router(db=db, get_current_user=get_current_user), prefix="/api")
    return TestClient(app)


def test_webhook_checkout_completed_activates_purchase(monkeypatch):
    monkeypatch.delenv("STRIPE_TRAINER_PACKAGE_WEBHOOK_SECRET", raising=False)
    db = _FakeDB()
    db.trainer_package_purchases.rows.append({
        "id": "tpp-1", "status": "pending", "lesson_credits_total": 10, "lesson_credits_remaining": 0,
        "trainer_user_id": "trainer-1", "rider_id": "rider-1", "package_name": "Ten lessons", **_SAVED_SESSION,
    })
    client = _webhook_client(db)

    r = client.post("/api/webhook/stripe-trainer-packages", json={
        "id": "evt_1", "type": "checkout.session.completed",
        "data": {"object": {**_PAID_SESSION, "metadata": {"trainer_package_purchase_id": "tpp-1"}, "payment_intent": "pi_1"}},
    })
    assert r.status_code == 200, r.text
    row = db.trainer_package_purchases.rows[0]
    assert row["status"] == "active"
    assert row["lesson_credits_remaining"] == 10
    assert row["stripe_payment_intent_id"] == "pi_1"
    # Founder finding 27 Sep 2026: the trainer is told at once, with a link to schedule.
    note = next(n for n in db.notifications.rows if n["event_type"] == "trainer_package.purchased")
    assert note["user_id"] == row["trainer_user_id"] and note["read_at"] is None
    assert note["link"] == f"/lessons?rider={row['rider_id']}" and note["link_label"] == "Schedule now"


def test_webhook_account_updated_syncs_status(monkeypatch):
    monkeypatch.delenv("STRIPE_TRAINER_PACKAGE_WEBHOOK_SECRET", raising=False)
    db = _FakeDB()
    db.users.rows.append(_trainer(stripe_connect_account_id="acct_1", stripe_connect_status="pending"))
    client = _webhook_client(db)

    r = client.post("/api/webhook/stripe-trainer-packages", json={
        "id": "evt_2", "type": "account.updated",
        "data": {"object": {"id": "acct_1", "charges_enabled": True, "payouts_enabled": True}},
    })
    assert r.status_code == 200, r.text
    assert db.users.rows[0]["stripe_connect_status"] == "active"


def test_webhook_records_a_trainer_payout_and_the_status_route_shows_it(monkeypatch):
    """F-27-7 (2 Oct 2026): the founder's first live payout, $0.99 on 29 Sep,
    belonged to the trainer's account; a trainer's payouts are now recorded and
    shown on the trainer's payouts panel."""
    monkeypatch.delenv("STRIPE_TRAINER_PACKAGE_WEBHOOK_SECRET", raising=False)
    db = _FakeDB()
    trainer = _trainer(stripe_connect_account_id="acct_1", stripe_connect_status="active")
    db.users.rows.append(trainer)
    client = _webhook_client(db)

    r = client.post("/api/webhook/stripe-trainer-packages", json={
        "id": "evt_po_t1", "type": "payout.paid", "account": "acct_1",
        "data": {"object": {"id": "po_t1", "object": "payout", "amount": 99, "currency": "usd", "status": "paid",
                            "arrival_date": 1790000000, "created": 1789990000, "automatic": True}},
    })

    assert r.status_code == 200, r.text
    row = db.provider_payouts.rows[0]
    assert (row["owner_kind"], row["owner_id"], row["amount_cents"], row["status"]) == ("individual", trainer["id"], 99, "paid")
    status_client = _client(trainer, db)
    payouts = (status_client[0] if isinstance(status_client, tuple) else status_client).get("/api/trainer/connect/status").json()["payouts"]
    assert payouts["count"] == 1 and payouts["last"]["amount_cents"] == 99


def test_a_parent_buys_for_the_child_they_are_a_verified_guardian_of(monkeypatch):
    """F-25-6 (2 Oct 2026): the case the consent guard was built for. Before
    this only a horse owner had a buying surface."""
    calls, db = _guard_setup(monkeypatch)
    db.riders.rows.append({"id": "rider-1", "barn_id": "barn-1", "full_name": "Kid Rider", "student_profile_id": "student_1"})
    db.student_profiles.rows.append({"id": "student_1", "barn_id": "barn-1", "minor_status": "minor_13_to_17"})
    scope = student_workflow_scope("student_1", WORKFLOW_PAYMENT)
    db.guardian_links.rows.append({
        "id": "link_1", "barn_id": "barn-1", "student_profile_id": "student_1",
        "guardian_user_id": "parent-1", "status": GUARDIAN_LINK_ACTIVE,
        "authority_scopes": [AUTHORITY_SCOPE_BILLING_PAYMENT], "version": 1,
    })
    db.guardian_workflow_consents.rows.append({
        "id": "consent_1", "barn_id": "barn-1", "student_profile_id": "student_1",
        "guardian_user_id": "parent-1", "workflow": WORKFLOW_PAYMENT,
        "scope_reference": scope, "policy_version": "billing-payment-v1",
        "status": CONSENT_GRANTED, "version": 1,
    })
    parent, _ = _client(_owner(id="parent-1", role="parent"), db)

    assert parent.get("/api/trainer-packages/buyable-riders").json() == [{"id": "rider-1", "full_name": "Kid Rider"}]
    r = parent.post("/api/trainer-packages/tpkg-1/purchase", json={"rider_id": "rider-1"})

    assert r.status_code == 200, r.text
    assert db.trainer_package_purchases.rows[0]["purchased_by_user_id"] == "parent-1"


def test_a_buyer_cannot_buy_for_or_see_a_rider_outside_their_family(monkeypatch):
    calls, db = _guard_setup(monkeypatch)
    db.riders.rows.extend([
        {"id": "rider-1", "barn_id": "barn-1", "full_name": "Someone Else", "age": 34},
        {"id": "rider-2", "barn_id": "barn-1", "full_name": "Other Child", "minor_status": "minor_13_to_17"},
    ])
    for role in ("horse_owner", "parent", "rider", "trainer", "groom"):
        buyer, _ = _client(_owner(id=f"{role}-x", role=role), db)
        assert buyer.get("/api/trainer-packages/buyable-riders").json() == [], role
        for rider in ("rider-1", "rider-2"):
            assert buyer.post("/api/trainer-packages/tpkg-1/purchase", json={"rider_id": rider}).status_code == 404, (role, rider)
    assert calls == [] and db.trainer_package_purchases.rows == []


def test_barn_management_buys_for_any_rider_and_a_minor_account_never_buys(monkeypatch):
    calls, db = _guard_setup(monkeypatch)
    db.riders.rows.append({"id": "rider-1", "barn_id": "barn-1", "full_name": "Sam Rider", "age": 34})
    for role in ("admin", "barn_owner", "barn_manager"):
        staff, _ = _client(_owner(id=f"{role}-1", role=role), db)
        assert [r["id"] for r in staff.get("/api/trainer-packages/buyable-riders").json()] == ["rider-1"], role
    manager, _ = _client(_owner(id="mgr-1", role="barn_manager"), db)
    assert manager.post("/api/trainer-packages/tpkg-1/purchase", json={"rider_id": "rider-1"}).status_code == 200

    minor, _ = _client(_owner(id="kid-acct", role="horse_owner", minor_status="minor_13_to_17"), db)
    assert minor.get("/api/trainer-packages").status_code == 403
    assert minor.get("/api/trainer-packages/buyable-riders").status_code == 403
    assert minor.get("/api/trainer-packages/payment-options").status_code == 403
    assert minor.post("/api/trainer-packages/tpkg-1/purchase", json={"rider_id": "rider-1"}).status_code == 403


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
    monkeypatch.setenv("STRIPE_TRAINER_PACKAGE_WEBHOOK_SECRET", "whsec_platform_endpoint")
    monkeypatch.setenv("STRIPE_TRAINER_PACKAGE_CONNECT_WEBHOOK_SECRET", "whsec_connect_endpoint")
    monkeypatch.setenv("STRIPE_API_KEY", "sk_test_webhook_proof")
    db = _FakeDB()
    db.users.rows.append(_trainer(stripe_connect_account_id="acct_1", stripe_connect_status="pending"))
    client = _webhook_client(db)
    payload = json.dumps({"id": "evt_connect_1", "object": "event", "type": "account.updated",
                          "data": {"object": {"id": "acct_1", "charges_enabled": True, "payouts_enabled": True}}}).encode()

    r = client.post("/api/webhook/stripe-trainer-packages", content=payload,
                    headers={"Stripe-Signature": _stripe_signature(payload, "whsec_connect_endpoint"),
                             "Content-Type": "application/json"})
    assert r.status_code == 200, r.text
    assert db.users.rows[0]["stripe_connect_status"] == "active"

    other = payload.replace(b"evt_connect_1", b"evt_connect_2")
    unknown = client.post("/api/webhook/stripe-trainer-packages", content=other,
                          headers={"Stripe-Signature": _stripe_signature(other, "whsec_unrelated"),
                                   "Content-Type": "application/json"})
    assert unknown.status_code == 400
    assert len(db.trainer_package_billing_events.rows) == 1


def test_webhook_is_idempotent(monkeypatch):
    monkeypatch.delenv("STRIPE_TRAINER_PACKAGE_WEBHOOK_SECRET", raising=False)
    db = _FakeDB()
    db.trainer_package_purchases.rows.append({"id": "tpp-1", "status": "pending", "lesson_credits_total": 5, **_SAVED_SESSION})
    client = _webhook_client(db)
    body = {
        "id": "evt_dup", "type": "checkout.session.completed",
        "data": {"object": {**_PAID_SESSION, "metadata": {"trainer_package_purchase_id": "tpp-1"}, "payment_intent": "pi_1"}},
    }
    assert client.post("/api/webhook/stripe-trainer-packages", json=body).json() == {"ok": True}
    assert client.post("/api/webhook/stripe-trainer-packages", json=body).json() == {"ok": True, "duplicate": True}


def test_webhook_ledger_row_records_account_object_and_outcome(monkeypatch):
    """F-25-5 (27 Sep 2026): the ledger row names the connected account, the
    Stripe object and the outcome, not just id, type and time."""
    monkeypatch.delenv("STRIPE_TRAINER_PACKAGE_WEBHOOK_SECRET", raising=False)
    db = _FakeDB()
    db.trainer_package_purchases.rows.append({"id": "tpp-1", "status": "pending", "lesson_credits_total": 5, **_SAVED_SESSION})
    client = _webhook_client(db)
    r = client.post("/api/webhook/stripe-trainer-packages", json={
        "id": "evt_led", "type": "checkout.session.completed", "account": "acct_trainer", "livemode": True,
        "data": {"object": {**_PAID_SESSION, "object": "checkout.session",
                            "metadata": {"trainer_package_purchase_id": "tpp-1"}, "payment_intent": "pi_1"}},
    })
    assert r.status_code == 200
    row = db.trainer_package_billing_events.rows[0]
    assert row["processing_status"] == "ok" and row["summary"] == "purchase_activated tpp-1"
    assert row["resource_id"] == "tpp-1" and row["account"] == "acct_trainer"
    assert row["object_id"] == "cs_1" and row["object_type"] == "checkout.session" and row["livemode"] is True
    assert row["processed_at"] and row["retry_count"] == 0 and row["last_error_class"] is None

    ignored = client.post("/api/webhook/stripe-trainer-packages", json={"id": "evt_other", "type": "charge.refunded", "data": {"object": {}}})
    assert ignored.json() == {"ok": True}
    assert db.trainer_package_billing_events.rows[1]["processing_status"] == "ignored"
    assert db.trainer_package_billing_events.rows[1]["summary"] == "ignored charge.refunded"


def test_webhook_failed_delivery_is_recorded_and_replayable(monkeypatch):
    """A handler exception closes the row as failed with the error class and
    answers 500 so Stripe retries; the retry reprocesses instead of being
    answered as a duplicate, and a later duplicate is still short-circuited."""
    monkeypatch.delenv("STRIPE_TRAINER_PACKAGE_WEBHOOK_SECRET", raising=False)
    from routes import trainer_billing_packages as module
    calls = {"n": 0}

    async def flaky(db, obj, request=None):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("stripe hiccup")
        return {"status": "eligible"}  # applied to the row that owns the account

    monkeypatch.setattr(module.kyc, "apply_account_update", flaky)
    db = _FakeDB()
    client = _webhook_client(db)
    body = {"id": "evt_fail", "type": "account.updated", "account": "acct_1",
            "data": {"object": {"id": "acct_1", "object": "account"}}}

    first = client.post("/api/webhook/stripe-trainer-packages", json=body)
    assert first.status_code == 500
    row = db.trainer_package_billing_events.rows[0]
    assert row["processing_status"] == "failed" and row["last_error_class"] == "RuntimeError"
    assert row["summary"] == "handler_exception account.updated"

    second = client.post("/api/webhook/stripe-trainer-packages", json=body)
    assert second.json() == {"ok": True}
    assert calls["n"] == 2
    row = db.trainer_package_billing_events.rows[0]
    assert row["processing_status"] == "ok" and row["retry_count"] == 1
    assert row["summary"] == "account_synced acct_1" and row["last_error_class"] is None

    third = client.post("/api/webhook/stripe-trainer-packages", json=body)
    assert third.json() == {"ok": True, "duplicate": True}
    assert calls["n"] == 2 and len(db.trainer_package_billing_events.rows) == 1


def test_webhook_checkout_for_unknown_purchase_is_marked_failed(monkeypatch):
    """Metadata naming a purchase that does not exist is a defect to find, not
    a silent 200: the row closes as failed so an operator can see it, and a
    resend from Stripe replays it once the purchase row exists."""
    monkeypatch.delenv("STRIPE_TRAINER_PACKAGE_WEBHOOK_SECRET", raising=False)
    db = _FakeDB()
    client = _webhook_client(db)
    body = {"id": "evt_missing", "type": "checkout.session.completed",
            "data": {"object": {**_PAID_SESSION, "metadata": {"trainer_package_purchase_id": "tpp-ghost"}, "payment_intent": "pi_1"}}}
    assert client.post("/api/webhook/stripe-trainer-packages", json=body).status_code == 200
    row = db.trainer_package_billing_events.rows[0]
    assert row["processing_status"] == "failed" and row["summary"] == "purchase_missing tpp-ghost"

    db.trainer_package_purchases.rows.append({"id": "tpp-ghost", "status": "pending", "lesson_credits_total": 3, **_SAVED_SESSION})
    assert client.post("/api/webhook/stripe-trainer-packages", json=body).json() == {"ok": True}
    assert db.trainer_package_purchases.rows[0]["status"] == "active"
    assert db.trainer_package_billing_events.rows[0]["processing_status"] == "ok"


def _bank_purchase(**over):
    row = {"id": "tpp-ach", "status": "pending", "lesson_credits_total": 4, "lesson_credits_remaining": 0,
           "payment_rail": "bank_transfer", "settlement_status": "awaiting_authorization",
           "stripe_checkout_session_id": "cs_ach", "amount_cents": 40000,  # FF-33-R005: what _session_event reports
           "trainer_user_id": "trainer-1", "purchased_by_user_id": "owner-1", "rider_id": "rider-1", "package_name": "Four lessons"}
    row.update(over)
    return row


def _session_event(event_id, event_type, purchase_id="tpp-ach", **obj):
    o = {"id": "cs_ach", "object": "checkout.session", "metadata": {"trainer_package_purchase_id": purchase_id}, "payment_intent": "pi_ach",
         "amount_total": 40000, "currency": "usd"}
    o.update(obj)
    return {"id": event_id, "type": event_type, "data": {"object": o}}


def test_bank_transfer_completed_event_does_not_issue_credits(monkeypatch):
    """Terms clause 3.5: checkout.session.completed with payment_status unpaid
    is the authorisation, not the payment. The purchase waits."""
    monkeypatch.delenv("STRIPE_TRAINER_PACKAGE_WEBHOOK_SECRET", raising=False)
    db = _FakeDB()
    db.trainer_package_purchases.rows.append(_bank_purchase())
    client = _webhook_client(db)
    r = client.post("/api/webhook/stripe-trainer-packages", json=_session_event("evt_a1", "checkout.session.completed", payment_status="unpaid"))
    assert r.status_code == 200
    row = db.trainer_package_purchases.rows[0]
    assert row["status"] == "pending" and row["lesson_credits_remaining"] == 0
    assert row["settlement_status"] == "processing" and row["authorized_at"]
    assert db.notifications.rows == []
    assert db.trainer_package_billing_events.rows[0]["summary"] == "purchase_awaiting_settlement tpp-ach"


def test_card_completed_event_with_paid_status_still_activates(monkeypatch):
    monkeypatch.delenv("STRIPE_TRAINER_PACKAGE_WEBHOOK_SECRET", raising=False)
    db = _FakeDB()
    db.trainer_package_purchases.rows.append({"id": "tpp-card", "status": "pending", "lesson_credits_total": 2, "payment_rail": "card",
                                              "stripe_checkout_session_id": "cs_ach", "amount_cents": 40000})
    client = _webhook_client(db)
    client.post("/api/webhook/stripe-trainer-packages", json=_session_event("evt_c1", "checkout.session.completed", purchase_id="tpp-card", payment_status="paid"))
    row = db.trainer_package_purchases.rows[0]
    assert row["status"] == "active" and row["lesson_credits_remaining"] == 2
    assert "settlement_status" not in row


def test_async_payment_succeeded_settles_and_issues_credits(monkeypatch):
    monkeypatch.delenv("STRIPE_TRAINER_PACKAGE_WEBHOOK_SECRET", raising=False)
    db = _FakeDB()
    db.trainer_package_purchases.rows.append(_bank_purchase(settlement_status="processing"))
    db.riders.rows.append({"id": "rider-1", "full_name": "Sam Rider"})
    client = _webhook_client(db)
    r = client.post("/api/webhook/stripe-trainer-packages", json=_session_event("evt_a2", "checkout.session.async_payment_succeeded", payment_status="paid"))
    assert r.status_code == 200
    row = db.trainer_package_purchases.rows[0]
    assert row["status"] == "active" and row["lesson_credits_remaining"] == 4
    assert row["settlement_status"] == "settled" and row["settled_at"]
    note = next(n for n in db.notifications.rows if n["event_type"] == "trainer_package.purchased")
    assert note["user_id"] == "trainer-1"
    assert db.trainer_package_billing_events.rows[0]["summary"] == "purchase_activated tpp-ach"


def test_async_payment_failed_cancels_and_records_the_returned_fee(monkeypatch):
    """Terms clauses 3.4 and 3.6: no credits, purchase failed, $25 recorded as
    due, buyer told. The trainer is not notified of a sale that did not happen."""
    monkeypatch.delenv("STRIPE_TRAINER_PACKAGE_WEBHOOK_SECRET", raising=False)
    # #1775: the webhook reads the PaymentIntent to tell a return from a failed verification; a return's intent.
    monkeypatch.setenv("STRIPE_API_KEY", "sk_test_trainer_proof")
    calls: List[Dict[str, Any]] = []
    monkeypatch.setattr("routes.trainer_billing_packages.stripe_client", lambda api_key=None: _FakeStripeClient(
        calls, "unpaid", "requires_payment_method", intent_error={"code": "insufficient_funds"}))
    db = _FakeDB()
    db.trainer_package_purchases.rows.append(_bank_purchase(settlement_status="processing"))
    client = _webhook_client(db)
    r = client.post("/api/webhook/stripe-trainer-packages", json=_session_event("evt_a3", "checkout.session.async_payment_failed", payment_status="unpaid"))
    assert r.status_code == 200
    row = db.trainer_package_purchases.rows[0]
    assert row["status"] == "failed" and row["lesson_credits_remaining"] == 0
    assert row["settlement_status"] == "returned" and row["failed_at"]
    assert row["returned_payment_fee_due_cents"] == 2500 and row["returned_payment_fee_status"] == "uncollected"
    notes = db.notifications.rows
    assert [n["event_type"] for n in notes] == ["trainer_package.payment_returned"]
    assert notes[0]["user_id"] == "owner-1" and "$25.00" in notes[0]["summary"]
    assert db.trainer_package_billing_events.rows[0]["summary"] == "purchase_failed tpp-ach"


def test_async_payment_failed_after_activation_is_flagged_not_voided(monkeypatch):
    monkeypatch.delenv("STRIPE_TRAINER_PACKAGE_WEBHOOK_SECRET", raising=False)
    db = _FakeDB()
    db.trainer_package_purchases.rows.append(_bank_purchase(status="active", lesson_credits_remaining=3, settlement_status="settled"))
    client = _webhook_client(db)
    r = client.post("/api/webhook/stripe-trainer-packages", json=_session_event("evt_a4", "checkout.session.async_payment_failed"))
    assert r.status_code == 200
    assert db.trainer_package_purchases.rows[0]["status"] == "active"
    row = db.trainer_package_billing_events.rows[0]
    assert row["processing_status"] == "failed" and row["summary"] == "failure_after_activation tpp-ach"


def test_charge_for_rail_never_lets_the_discount_exceed_the_fee():
    for proceeds in (1000, 1001, 1337, 15000, 62500, 150000, 999999):
        pricing = tbp.package_pricing(proceeds)
        bank = tbp.charge_for_rail(pricing, "bank_transfer")
        assert bank["application_fee_cents"] >= 200
        assert bank["amount_cents"] - bank["application_fee_cents"] == proceeds
        card = tbp.charge_for_rail(pricing, "card")
        assert card["amount_cents"] - card["application_fee_cents"] == proceeds


# ---------------------------------------------------------------------------
# Per-lesson decrement — routes/operations.py's new POST /lessons/{id}/complete
# ---------------------------------------------------------------------------

async def _noop_list_collection(name, query=None, sort_field=None, limit=500):
    raise AssertionError("list_collection should not be called by these tests")


def _clean(doc):
    if doc:
        doc.pop("_id", None)
    return doc


def _new_id():
    import uuid
    return str(uuid.uuid4())


def _ops_client(user: Dict[str, Any], db: _FakeDB):
    async def get_current_user():
        return dict(user)

    app = FastAPI()
    app.include_router(build_operations_router(
        db=db, get_current_user=get_current_user,
        list_collection=_noop_list_collection, clean=_clean, new_id=_new_id,
    ), prefix="/api")
    return TestClient(app)


def _lesson_row(**overrides):
    row = {
        "id": "lesson-1", "barn_id": "barn-1", "rider_id": "rider-1",
        "trainer_id": "trainer-1", "start_time": "2026-01-01T10:00:00Z",
        "completed": False,
    }
    row.update(overrides)
    return row


def test_complete_lesson_requires_existing_lesson(ctx):
    assert ctx['call']('POST','/lessons/no-such-lesson/complete',{}).status_code==404


def test_complete_lesson_rejects_cancelled(ctx):
    lesson=ctx['lesson']();path=f"/lessons/{lesson['id']}"
    assert ctx['call']('POST',path+'/cancel',{'reason':'Synthetic cancellation control'}).status_code==200
    assert ctx['call']('POST',path+'/complete',{}).status_code==409


def test_complete_lesson_rejects_already_completed(ctx):
    lesson=ctx['lesson']();path=f"/lessons/{lesson['id']}/complete"
    assert ctx['call']('POST',path,{}).status_code==200
    assert ctx['call']('POST',path,{}).status_code==409


def test_complete_lesson_without_package_still_completes(ctx):
    ctx['db'].trainer_package_purchases.delete_one({'id':ctx['purchase']})
    lesson=ctx['lesson']();response=ctx['call']('POST',f"/lessons/{lesson['id']}/complete",{'notes':'Great progress'})
    assert response.status_code==200,response.text
    assert response.json()['completed'] is True and response.json()['completion_notes']=='Great progress'


def test_complete_lesson_decrements_active_package_purchase(ctx):
    ctx['db'].trainer_package_purchases.update_one({'id':ctx['purchase']},{'$set':{'lesson_credits_total':10,'lesson_credits_remaining':3}})
    lesson=ctx['lesson']();response=ctx['call']('POST',f"/lessons/{lesson['id']}/complete",{})
    assert response.status_code==200,response.text
    purchase=ctx['db'].trainer_package_purchases.find_one({'id':ctx['purchase']})
    assert purchase['lesson_credits_remaining']==2 and purchase['status']=='active'


def test_complete_lesson_depletes_package_at_zero(ctx):
    ctx['db'].trainer_package_purchases.update_one({'id':ctx['purchase']},{'$set':{'lesson_credits_total':10,'lesson_credits_remaining':1}})
    lesson=ctx['lesson']();response=ctx['call']('POST',f"/lessons/{lesson['id']}/complete",{})
    assert response.status_code==200,response.text
    purchase=ctx['db'].trainer_package_purchases.find_one({'id':ctx['purchase']})
    assert purchase['lesson_credits_remaining']==0 and purchase['status']=='depleted'


def test_complete_lesson_ignores_depleted_or_other_trainer_purchases(ctx):
    db=ctx['db'];db.trainer_package_purchases.delete_one({'id':ctx['purchase']})
    db.trainer_package_purchases.insert_many([
        {'id':'tpp-depleted','barn_id':ctx['barn'],'rider_id':ctx['rider'],'trainer_user_id':ctx['trainer'],'status':'depleted','lesson_credits_total':10,'lesson_credits_remaining':0},
        {'id':'tpp-other-trainer','barn_id':ctx['barn'],'rider_id':ctx['rider'],'trainer_user_id':'other-trainer','status':'active','lesson_credits_total':10,'lesson_credits_remaining':5}])
    lesson=ctx['lesson']();response=ctx['call']('POST',f"/lessons/{lesson['id']}/complete",{})
    assert response.status_code==200,response.text
    by_id={row['id']:row for row in db.trainer_package_purchases.find({})}
    assert by_id['tpp-depleted']['lesson_credits_remaining']==0 and by_id['tpp-other-trainer']['lesson_credits_remaining']==5


# ---------------------------------------------------------------------------
# Founder findings 27 Sep 2026: reschedule until complete; undo a completion
# ---------------------------------------------------------------------------

def test_reschedule_moves_a_scheduled_lesson_and_keeps_history():
    db = _FakeDB()
    db.lessons.rows.append(_lesson_row(start_time="2026-01-01T10:00:00Z", duration_min=60))
    client = _ops_client(_trainer(), db)
    r = client.post("/api/lessons/lesson-1/reschedule", json={"start_time": "2026-01-02T15:30:00Z", "duration_min": 45, "reason": "rider request"})
    assert r.status_code == 200, r.text
    row = db.lessons.rows[0]
    assert row["start_time"] == "2026-01-02T15:30:00Z" and row["duration_min"] == 45
    assert row["reschedule_history"][0]["from"] == "2026-01-01T10:00:00Z" and row["reschedule_history"][0]["reason"] == "rider request"
    assert client.post("/api/lessons/lesson-1/reschedule", json={"start_time": "not a date"}).status_code == 422


def test_reschedule_is_refused_once_complete_or_cancelled():
    db = _FakeDB()
    db.lessons.rows.append(_lesson_row(completed=True))
    db.lessons.rows.append(_lesson_row(id="lesson-2", cancelled=True, status="cancelled"))
    client = _ops_client(_trainer(), db)
    assert client.post("/api/lessons/lesson-1/reschedule", json={"start_time": "2026-01-02T15:30:00Z"}).status_code == 409
    assert client.post("/api/lessons/lesson-2/reschedule", json={"start_time": "2026-01-02T15:30:00Z"}).status_code == 409


def test_reopen_restores_the_credit_the_completion_spent(ctx):
    db=ctx['db'];db.trainer_package_purchases.update_one({'id':ctx['purchase']},{'$set':{'lesson_credits_total':1,'lesson_credits_remaining':1}})
    lesson=ctx['lesson']();path=f"/lessons/{lesson['id']}"
    assert ctx['call']('POST',path+'/complete',{}).status_code==200
    purchase=db.trainer_package_purchases.find_one({'id':ctx['purchase']})
    assert purchase['status']=='depleted' and purchase['lesson_credits_remaining']==0
    assert db.lessons.find_one({'id':lesson['id']})['package_credit_purchase_id']==ctx['purchase']
    response=ctx['call']('POST',path+'/reopen',{'reason':'wrong rider'});assert response.status_code==200,response.text
    reopened=db.lessons.find_one({'id':lesson['id']});purchase=db.trainer_package_purchases.find_one({'id':ctx['purchase']})
    assert reopened['completed'] is False and reopened['package_credit_purchase_id'] is None and reopened['reopen_reason']=='wrong rider'
    assert purchase['status']=='active' and purchase['lesson_credits_remaining']==1 and purchase['depleted_at'] is None
    assert ctx['call']('POST',path+'/reopen',{}).status_code==409
    assert db.trainer_package_purchases.find_one({'id':ctx['purchase']})['lesson_credits_remaining']==1


@pytest.fixture
def expiry_on(monkeypatch):
    """Credit expiry acts only while TRAINING_FEATURES names packages and credit_expiry (16 Nov 2026)."""
    monkeypatch.setenv("TRAINING_FEATURES", "packages,credit_expiry")


def test_reopen_without_a_spent_credit_only_reopens(ctx):
    db=ctx['db'];db.trainer_package_purchases.delete_one({'id':ctx['purchase']})
    lesson=ctx['lesson']();path=f"/lessons/{lesson['id']}"
    assert ctx['call']('POST',path+'/complete',{}).status_code==200
    response=ctx['call']('POST',path+'/reopen',{});assert response.status_code==200,response.text
    assert db.lessons.find_one({'id':lesson['id']})['completed'] is False and db.trainer_package_purchases.count_documents({})==0


def test_reopen_after_expiry_returns_the_credit_to_the_forfeit_not_the_balance(ctx, expiry_on):
    """FF-14-R006: a lesson undone after its package's credits expired gives back an
    expired credit, which follows the at-expiry terms instead of rejoining the balance."""
    import asyncio, motor.motor_asyncio
    from datetime import datetime, timedelta, timezone
    from core import trainer_package_expiry as package_expiry
    db=ctx['db'];pid=ctx['purchase']
    db.trainer_package_purchases.update_one({'id':pid},{'$set':{'lesson_credits_total':2,'lesson_credits_remaining':2}})
    lesson=ctx['lesson']();path=f"/lessons/{lesson['id']}"
    assert ctx['call']('POST',path+'/complete',{}).status_code==200
    expired=(datetime.now(timezone.utc)-timedelta(minutes=1)).isoformat()
    db.trainer_package_purchases.update_one({'id':pid},{'$set':{'credit_expires_at':expired,'credit_expiry':{
        'expires':True,'expires_after_days':30,'at_expiry':'forfeit','refund_form':None,'terms_version':1}}})

    async def sweep():
        client=motor.motor_asyncio.AsyncIOMotorClient(os.environ['MONGO_URL'])
        try:return await package_expiry.apply_expiry(client[db.name],pid)
        finally:client.close()
    assert asyncio.run(sweep())['outcome']=='forfeited'
    response=ctx['call']('POST',path+'/reopen',{'reason':'wrong rider'});assert response.status_code==200,response.text
    purchase=db.trainer_package_purchases.find_one({'id':pid})
    assert (purchase['lesson_credits_remaining'],purchase['forfeited_credits'])==(0,2)
    assert [e.get('actor') for e in purchase['credit_forfeits']]==['expiry','lesson_reopened']
    assert purchase['credit_forfeits'][1]['lesson_id']==lesson['id']


def _expire_with_refund_terms_and_settle(ctx, form, settled_state):
    """A two-credit refund-terms package: one lesson delivered, the other credit expired and held
    as refund due, then settled (as the cash or credit route leaves it). Returns the lesson path."""
    import asyncio, motor.motor_asyncio
    from datetime import datetime, timedelta, timezone
    from core import trainer_package_expiry as package_expiry
    db=ctx['db'];pid=ctx['purchase']
    db.trainer_package_purchases.update_one({'id':pid},{'$set':{'lesson_credits_total':2,'lesson_credits_remaining':2,
        'amount_cents':2140,'trainer_proceeds_cents':2000,'platform_service_fee_cents':140,'stripe_payment_intent_id':'pi_settled',
        'credit_expires_at':(datetime.now(timezone.utc)+timedelta(days=30)).isoformat(),
        'credit_expiry':{'expires':True,'expires_after_days':30,'at_expiry':'refund','refund_form':form,'terms_version':1}}})
    lesson=ctx['lesson']();path=f"/lessons/{lesson['id']}"
    assert ctx['call']('POST',path+'/complete',{}).status_code==200
    db.trainer_package_purchases.update_one({'id':pid},{'$set':{'credit_expires_at':(datetime.now(timezone.utc)-timedelta(minutes=1)).isoformat()}})

    async def sweep():
        client=motor.motor_asyncio.AsyncIOMotorClient(os.environ['MONGO_URL'])
        try:return await package_expiry.apply_expiry(client[db.name],pid)
        finally:client.close()
    assert asyncio.run(sweep())['outcome']=='refund_due'
    entry_id=db.trainer_package_purchases.find_one({'id':pid})['refund_due'][0]['id']
    if form=='account_credit':
        # Settled through the real credit route (no Stripe call).
        r=ctx['call']('POST',f"/trainer/package-purchases/{pid}/refund-due/credit",{'refund_due_entry_id':entry_id,'reason':'Expired'})
        assert r.status_code==200,r.text
    else:
        # As the cash route leaves it after a $10.00 refund of proceeds (that route calls Stripe).
        db.trainer_package_purchases.update_one({'id':pid},{'$set':{'refund_due.0.state':settled_state,'refund_due_credits':0,
            'refunded_credits':1,'refunded_amount_cents':1000,'status':'refunded'}})
    assert db.trainer_package_purchases.find_one({'id':pid})['status']=='refunded'
    return path, sweep


def _reopened_due(ctx):
    purchase=ctx['db'].trainer_package_purchases.find_one({'id':ctx['purchase']})
    [due]=[e for e in purchase['refund_due'] if e['state']=='due']
    return purchase, due


def test_a_lesson_undone_after_a_cash_settlement_reopens_the_purchase_for_confirmation(ctx, expiry_on):
    """FU-FIN-02 (Training, 1 Nov): the obligation is the open due entry, not the status. The
    settled purchase goes back to the held refund-due state, never active, and the trainer is
    told again, keyed on the new entry, until the notice is written."""
    import asyncio
    db=ctx['db'];pid=ctx['purchase']
    path,sweep=_expire_with_refund_terms_and_settle(ctx,'cash','refunded')
    assert ctx['call']('POST',path+'/reopen',{'reason':'wrong rider'}).status_code==200
    purchase,due=_reopened_due(ctx)
    assert (purchase['status'],purchase['lesson_credits_remaining'],purchase['refund_due_credits'])==('depleted',0,1)
    assert (due['reason'],due['refund_form'])==('lesson_reopened','cash') and purchase['refund_due_reopened_at']
    # Training's own update still lands beside Finance's operators (their "$set" keys merge).
    assert [e['restored'] for e in purchase['lesson_credit_events']]==[True]
    assert (purchase['expiry_notice_pending'],purchase['expiry_notice_entry_id'])==(True,due['id'])
    assert asyncio.run(sweep())['notice_pending'] is False  # the hourly sweep writes the owed notice
    assert db.notifications.count_documents({'id':f"trainer-package-expiry-due-{due['id']}",'user_id':ctx['trainer']})==1
    assert db.trainer_package_purchases.find_one({'id':pid})['expiry_notice_pending'] is False
    preview=ctx['call']('GET',f"/trainer/package-purchases/{pid}/refund-preview?refund_due_entry_id={due['id']}")
    assert preview.status_code==200,preview.text  # the cash route accepts the reopened purchase
    assert (preview.json()['credits_to_refund'],preview.json()['source'])==(1,'refund_due')
    # A partial refund of proceeds; the earlier $10.00 still counts against what was paid.
    assert (preview.json()['refund_cents'],preview.json()['fee_refunded_cents'])==(1000,0)


def test_a_lesson_undo_refuses_expiry_operators_that_would_override_its_own(ctx, monkeypatch, expiry_on):
    """Training, 1 Nov: Finance's $set keys and the undo's own may never overlap; an overlap fails
    loudly (nothing is written) instead of one side silently overriding the other."""
    import pytest
    from core import trainer_package_expiry as package_expiry
    db=ctx['db'];pid=ctx['purchase']
    lesson=ctx['lesson']();path=f"/lessons/{lesson['id']}"
    assert ctx['call']('POST',path+'/complete',{}).status_code==200
    before=db.trainer_package_purchases.find_one({'id':pid},{'_id':0})
    monkeypatch.setattr(package_expiry,'returned_credit',lambda purchase,**kw:{'$set':{'updated_at':'overridden'}})
    with pytest.raises(RuntimeError, match="both set \\['updated_at'\\]"):
        ctx['call']('POST',path+'/reopen',{'reason':'wrong rider'})
    assert db.trainer_package_purchases.find_one({'id':pid},{'_id':0})==before
    assert db.lessons.find_one({'id':lesson['id']})['completed'] is True


def test_a_lesson_undone_after_an_account_credit_settlement_is_confirmable_as_credit(ctx, monkeypatch, expiry_on):
    from core import trainer_credit_ledger as L
    monkeypatch.setenv('FINANCE_FEATURES','account_credit');monkeypatch.setattr(L,'CREDIT_VALUE_RULE','proceeds')
    db0=ctx['db']
    db=ctx['db'];pid=ctx['purchase']
    path,sweep=_expire_with_refund_terms_and_settle(ctx,'account_credit','credited')
    assert ctx['call']('POST',path+'/reopen',{'reason':'wrong rider'}).status_code==200
    purchase,due=_reopened_due(ctx)
    assert (purchase['status'],purchase['expiry_notice_entry_id'])==('depleted',due['id'])
    r=ctx['call']('POST',f"/trainer/package-purchases/{pid}/refund-due/credit",{'refund_due_entry_id':due['id'],'reason':'Undone lesson'})
    assert r.status_code==200,r.text
    assert (r.json()['credits'],r.json()['credit_cents'])==(1,1000)
    settled=db.trainer_package_purchases.find_one({'id':pid})
    assert (settled['status'],settled['refund_due_credits'],settled['refunded_credits'])==('refunded',0,2)
    # Two credits issued from this purchase, each its own ledger entry; the wallet holds both.
    assert db0[L.ENTRIES].count_documents({'source_ref':{'$regex':f'^trainer-package-refund-due:{pid}:'}})==2
    assert db0[L.WALLETS].find_one({'trainer_user_id':ctx['trainer']})['balance_cents']==2000


def test_reopen_before_expiry_returns_the_credit_and_the_later_expiry_takes_it(ctx, expiry_on):
    """Training's case: undo while the credit is still unexpired behaves exactly as
    today; when the purchase later expires, that credit goes with the rest."""
    import asyncio, motor.motor_asyncio
    from datetime import datetime, timedelta, timezone
    from core import trainer_package_expiry as package_expiry
    db=ctx['db'];pid=ctx['purchase']
    future=(datetime.now(timezone.utc)+timedelta(days=30)).isoformat()
    db.trainer_package_purchases.update_one({'id':pid},{'$set':{'lesson_credits_total':1,'lesson_credits_remaining':1,
        'credit_expires_at':future,'credit_expiry':{'expires':True,'expires_after_days':30,'at_expiry':'forfeit','refund_form':None,'terms_version':1}}})
    lesson=ctx['lesson']();path=f"/lessons/{lesson['id']}"
    assert ctx['call']('POST',path+'/complete',{}).status_code==200
    assert db.trainer_package_purchases.find_one({'id':pid})['status']=='depleted'
    assert ctx['call']('POST',path+'/reopen',{'reason':'wrong rider'}).status_code==200
    purchase=db.trainer_package_purchases.find_one({'id':pid})
    assert (purchase['status'],purchase['lesson_credits_remaining'],purchase.get('forfeited_credits'))==('active',1,None)

    async def sweep(now):
        client=motor.motor_asyncio.AsyncIOMotorClient(os.environ['MONGO_URL'])
        try:return await package_expiry.apply_expiry(client[db.name],pid,now=now)
        finally:client.close()
    assert asyncio.run(sweep(datetime.now(timezone.utc)))['outcome']=='not_due'
    result=asyncio.run(sweep(datetime.now(timezone.utc)+timedelta(days=31)))
    assert (result['outcome'],result['credits'])==('forfeited',1)
    purchase=db.trainer_package_purchases.find_one({'id':pid})
    assert (purchase['lesson_credits_remaining'],purchase['forfeited_credits'],purchase['status'])==(0,1,'depleted')


# ---------------------------------------------------------------------------
# Refunds, Option C (FD-2026-09-27-37 decision 4; terms 4.1, 4.2, 4.2.1)
# ---------------------------------------------------------------------------

def _paid_purchase(**over):
    row = {"id": "tpp-r", "status": "active", "trainer_user_id": "trainer-1", "purchased_by_user_id": "owner-1",
           "rider_id": "rider-1", "package_name": "Ten lessons", "lesson_credits_total": 10, "lesson_credits_remaining": 10,
           "price": 160.5, "amount_cents": 16050, "package_price_cents": 16050, "discount_cents": 0,
           "trainer_proceeds_cents": 15000, "platform_service_fee_cents": 1050, "payment_rail": "card",
           "stripe_payment_intent_id": "pi_r"}
    row.update(over)
    return row


def test_refund_plan_returns_the_fee_only_on_a_full_unused_refund():
    plan = tbp.refund_plan(_paid_purchase(), 10)
    assert plan["full_unused_package"] is True
    assert plan["refund_cents"] == 16050 and plan["fee_refunded_cents"] == 1050 and plan["fee_retained_cents"] == 0
    assert "refunded in full because no lesson credit was used" in tbp.refund_disclosure(plan, "Ten lessons")
    assert "$160.50" in tbp.refund_disclosure(plan, "Ten lessons") and "$10.50" in tbp.refund_disclosure(plan, "Ten lessons")


def test_refund_plan_retains_the_fee_once_a_credit_was_used():
    plan = tbp.refund_plan(_paid_purchase(lesson_credits_remaining=7), 7)
    assert plan["full_unused_package"] is False and plan["credits_consumed"] == 3
    assert plan["proceeds_refunded_cents"] == 10500     # 7/10 of $150.00
    assert plan["fee_refunded_cents"] == 0 and plan["fee_retained_cents"] == 1050
    assert plan["refund_cents"] == 10500
    text = tbp.refund_disclosure(plan, "Ten lessons")
    assert "$105.00" in text and "platform service fee of $10.50 is retained because a lesson credit was used" in text


def test_refund_plan_retains_the_fee_on_a_partial_refund_of_an_unused_package():
    plan = tbp.refund_plan(_paid_purchase(), 4)
    assert plan["full_unused_package"] is False and plan["credits_consumed"] == 0
    assert plan["refund_cents"] == 6000 and plan["fee_retained_cents"] == 1050
    assert "not refunded in full" in tbp.refund_disclosure(plan, "Ten lessons")


def test_credits_the_trainer_removed_are_taken_out_never_counted_as_used():
    # FF-14-R007 (b): the trainer removed 2 of 10 unused credits, then the other 8 are refunded. The amount is the
    # same as for 8 credits refunded after 2 were used, but the fee is kept because the package wasn't refunded in
    # full, not because a credit was used: none was.
    plan = tbp.refund_plan(_paid_purchase(lesson_credits_remaining=8, removed_credits=2), 8)
    assert plan["credits_consumed"] == 0 and plan["full_unused_package"] is False
    assert plan["refund_cents"] == 12000 and plan["fee_retained_cents"] == 1050 and plan["fee_refunded_cents"] == 0
    text = tbp.refund_disclosure(plan, "Ten lessons")
    assert "retained because the package was not refunded in full" in text and "lesson credit was used" not in text


def test_a_removal_never_makes_a_refund_held_at_expiry_a_full_unused_one():
    # Every credit the buyer paid for can't come back once some were removed: the fee stays.
    plan = tbp.refund_plan(_paid_purchase(lesson_credits_remaining=0, removed_credits=2, refund_due_credits=8), 8,
                           source="refund_due")
    assert plan["full_unused_package"] is False and plan["fee_retained_cents"] == 1050 and plan["credits_consumed"] == 0


def test_partial_refund_capped_by_what_remains_paid_caps_the_reversal_too():
    # Earlier refunds from another path already returned most of the payment:
    # the trainer is never reversed more than the payer gets back.
    plan = tbp.refund_plan(_paid_purchase(lesson_credits_remaining=7, refunded_amount_cents=10000), 7)
    assert plan["refund_cents"] == 6050                  # 16050 paid - 10000 already refunded
    assert plan["proceeds_refunded_cents"] == 6050       # not the uncapped 10500
    assert plan["fee_retained_cents"] == 1050
    uncapped = tbp.refund_plan(_paid_purchase(lesson_credits_remaining=7), 7)
    assert uncapped["proceeds_refunded_cents"] == uncapped["refund_cents"] == 10500


def test_refund_plan_on_a_bank_transfer_purchase_refunds_what_was_paid():
    plan = tbp.refund_plan(_paid_purchase(amount_cents=15729, discount_cents=321, platform_service_fee_cents=729, payment_rail="bank_transfer"), 10)
    assert plan["refund_cents"] == 15729 and plan["fee_refunded_cents"] == 729


def test_refund_plan_rejects_bad_credit_counts():
    import pytest
    with pytest.raises(ValueError):
        tbp.refund_plan(_paid_purchase(), 11)
    with pytest.raises(ValueError):
        tbp.refund_plan(_paid_purchase(), 0)
    with pytest.raises(ValueError):
        tbp.refund_plan(_paid_purchase(lesson_credits_remaining=0, status="depleted"), 1)


def test_refund_plan_reads_a_legacy_purchase_row():
    plan = tbp.refund_plan({"lesson_credits_total": 1, "lesson_credits_remaining": 1, "price": 1.0}, 1)
    assert plan["paid_cents"] == 100 and plan["fee_cents"] == 0 and plan["refund_cents"] == 100


def test_refund_preview_shows_the_disclosure_before_committing():
    db = _FakeDB()
    db.trainer_package_purchases.rows.append(_paid_purchase(lesson_credits_remaining=7))
    client, _ = _client(_trainer(), db)
    r = client.get("/api/trainer/package-purchases/tpp-r/refund-preview")
    assert r.status_code == 200, r.text
    assert r.json()["refund_cents"] == 10500 and r.json()["fee_retained_cents"] == 1050
    assert "$10.50 is retained" in r.json()["disclosure"]
    r2 = client.get("/api/trainer/package-purchases/tpp-r/refund-preview?lesson_credits=2")
    assert r2.json()["refund_cents"] == 3000
    assert client.get("/api/trainer/package-purchases/tpp-r/refund-preview?lesson_credits=8").status_code == 422


def test_full_unused_refund_reverses_the_transfer_and_returns_the_fee(monkeypatch):
    monkeypatch.setenv("STRIPE_API_KEY", "sk_test_trainer_proof")
    calls: List[Dict[str, Any]] = []
    monkeypatch.setattr("routes.trainer_billing_packages.stripe_client", lambda api_key=None: _FakeStripeClient(calls))
    db = _FakeDB()
    db.trainer_package_purchases.rows.append(_paid_purchase())
    client, _ = _client(_trainer(), db)
    r = client.post("/api/trainer/package-purchases/tpp-r/refund", json={"reason": "Family moved away"})
    assert r.status_code == 200, r.text
    assert [c["kind"] for c in calls] == ["refund"]
    params = calls[0]["params"]
    assert params["payment_intent"] == "pi_r" and params["amount"] == 16050
    assert params["reverse_transfer"] is True and params["refund_application_fee"] is True
    row = db.trainer_package_purchases.rows[0]
    assert row["status"] == "refunded" and row["lesson_credits_remaining"] == 0
    assert row["refunded_amount_cents"] == 16050 and row["platform_fee_refunded_cents"] == 1050
    assert row["refunds"][0]["stripe_refund_id"] == "re_test_1"
    note = next(n for n in db.notifications.rows if n["event_type"] == "trainer_package.refunded")
    assert note["user_id"] == "owner-1" and "$160.50" in note["summary"] and "$10.50" in note["summary"]
    assert r.json()["disclosure"] == note["summary"]


def test_refund_after_a_used_credit_refunds_proceeds_only_and_reverses_exactly_that(monkeypatch):
    """Terms 4.2 Option C second limb and 4.2.1: the buyer gets the proceeds
    share, the fee stays, and the exact refunded proceeds come back from the
    trainer's transfer rather than a proportional slice that would leave the
    platform paying part of the trainer's refund."""
    monkeypatch.setenv("STRIPE_API_KEY", "sk_test_trainer_proof")
    calls: List[Dict[str, Any]] = []
    monkeypatch.setattr("routes.trainer_billing_packages.stripe_client", lambda api_key=None: _FakeStripeClient(calls))
    db = _FakeDB()
    db.trainer_package_purchases.rows.append(_paid_purchase(lesson_credits_remaining=7))
    client, _ = _client(_trainer(), db)
    r = client.post("/api/trainer/package-purchases/tpp-r/refund", json={"reason": "Rider injured", "lesson_credits": 7})
    assert r.status_code == 200, r.text
    assert [c["kind"] for c in calls] == ["refund", "payment_intent_retrieve", "transfer_reversal"]
    refund = calls[0]["params"]
    assert refund["amount"] == 10500 and refund["reverse_transfer"] is False and refund["refund_application_fee"] is False
    assert calls[1]["params"] == {"expand": ["latest_charge"]}
    assert calls[2]["transfer"] == "tr_1" and calls[2]["params"]["amount"] == 10500
    row = db.trainer_package_purchases.rows[0]
    assert row["status"] == "refunded" and row["platform_fee_retained_cents"] == 1050
    assert row["refunds"][0]["stripe_transfer_reversal_id"] == "trr_test_1"
    assert "$105.00" in row["last_refund_disclosure"] and "$10.50 is retained" in row["last_refund_disclosure"]


def test_partial_refund_leaves_the_purchase_active_with_fewer_credits(monkeypatch):
    monkeypatch.setenv("STRIPE_API_KEY", "sk_test_trainer_proof")
    calls: List[Dict[str, Any]] = []
    monkeypatch.setattr("routes.trainer_billing_packages.stripe_client", lambda api_key=None: _FakeStripeClient(calls))
    db = _FakeDB()
    db.trainer_package_purchases.rows.append(_paid_purchase(lesson_credits_remaining=8))
    client, _ = _client(_trainer(), db)
    r = client.post("/api/trainer/package-purchases/tpp-r/refund", json={"reason": "Two lessons back", "lesson_credits": 2})
    assert r.status_code == 200, r.text
    row = db.trainer_package_purchases.rows[0]
    assert row["status"] == "active" and row["lesson_credits_remaining"] == 6 and row["refunded_credits"] == 2
    assert row["refunded_amount_cents"] == 3000
    # A second refund of the rest is proportional to the original ten credits.
    r2 = client.post("/api/trainer/package-purchases/tpp-r/refund", json={"reason": "And the rest"})
    assert r2.status_code == 200, r2.text
    assert row["status"] == "refunded" and row["refunded_amount_cents"] == 3000 + 9000 and row["refunded_credits"] == 8


def test_refund_refusals():
    db = _FakeDB()
    db.trainer_package_purchases.rows.append(_paid_purchase(id="tpp-pending", status="pending", lesson_credits_remaining=0))
    db.trainer_package_purchases.rows.append(_paid_purchase(id="tpp-depleted", status="depleted", lesson_credits_remaining=0))
    db.trainer_package_purchases.rows.append(_paid_purchase(id="tpp-other", trainer_user_id="trainer-2"))
    db.trainer_package_purchases.rows.append(_paid_purchase(id="tpp-nopi", stripe_payment_intent_id=None))
    client, _ = _client(_trainer(), db)
    body = {"reason": "x"}
    assert client.post("/api/trainer/package-purchases/tpp-pending/refund", json=body).status_code == 409
    assert client.post("/api/trainer/package-purchases/tpp-depleted/refund", json=body).status_code == 409
    assert client.post("/api/trainer/package-purchases/tpp-other/refund", json=body).status_code == 404
    assert client.post("/api/trainer/package-purchases/tpp-nopi/refund", json=body).status_code == 409
    owner_client, _ = _client(_owner(), db)
    assert owner_client.post("/api/trainer/package-purchases/tpp-r/refund", json=body).status_code == 403


# ---------------------------------------------------------------------------
# Operator resync of a purchase from Stripe (Directive 26 F-26-5)
# ---------------------------------------------------------------------------

def _admin(**over):
    row = {"id": "admin-1", "role": "admin", "platform_role": "billing_admin", "_privileged_session": proven_verdict(), "email": "billing@example.com"}
    row.update(over)
    return row


def _stuck_bank_purchase(**over):
    row = _bank_purchase(id="tpp-stuck", settlement_status="processing", stripe_checkout_session_id="cs_stuck", stripe_payment_intent_id="pi_resync")
    row.update(over)
    return row


def test_resync_activates_a_purchase_whose_settlement_event_was_never_delivered(monkeypatch):
    monkeypatch.setenv("STRIPE_API_KEY", "sk_test_trainer_proof")
    calls: List[Dict[str, Any]] = []
    monkeypatch.setattr("routes.trainer_billing_packages.stripe_client", lambda api_key=None: _FakeStripeClient(calls, "paid", "succeeded"))
    db = _FakeDB()
    db.trainer_package_purchases.rows.append(_stuck_bank_purchase())
    db.riders.rows.append({"id": "rider-1", "full_name": "Sam Rider"})
    client, _ = _client(_admin(), db)
    r = client.post("/api/admin/billing/trainer-package-purchases/tpp-stuck/resync")
    assert r.status_code == 200, r.text
    assert r.json()["applied"] == "activated" and r.json()["session_payment_status"] == "paid"
    row = db.trainer_package_purchases.rows[0]
    assert row["status"] == "active" and row["lesson_credits_remaining"] == 4 and row["settlement_status"] == "settled"
    assert [n["event_type"] for n in db.notifications.rows] == ["trainer_package.purchased"]
    ledger_row = db.trainer_package_billing_events.rows[0]
    assert ledger_row["type"] == "operator.resync" and ledger_row["processing_status"] == "ok"
    assert ledger_row["summary"].startswith("purchase_activated tpp-stuck (operator resync by billing@example.com")
    assert [c["kind"] for c in calls] == ["checkout_session_retrieve", "payment_intent_retrieve"]


def test_resync_fails_a_purchase_whose_transfer_was_returned(monkeypatch):
    monkeypatch.setenv("STRIPE_API_KEY", "sk_test_trainer_proof")
    calls: List[Dict[str, Any]] = []
    # #1655: a returned transfer is the PaymentIntent's own failure: requires_payment_method with a last_payment_error.
    monkeypatch.setattr("routes.trainer_billing_packages.stripe_client", lambda api_key=None: _FakeStripeClient(
        calls, "unpaid", "requires_payment_method", intent_error={"code": "insufficient_funds"}))
    db = _FakeDB()
    db.trainer_package_purchases.rows.append(_stuck_bank_purchase())
    client, _ = _client(_admin(), db)
    r = client.post("/api/admin/billing/trainer-package-purchases/tpp-stuck/resync")
    assert r.status_code == 200, r.text
    assert r.json()["applied"] == "failed"
    row = db.trainer_package_purchases.rows[0]
    assert row["status"] == "failed" and row["returned_payment_fee_due_cents"] == 2500


def test_resync_leaves_a_still_processing_purchase_alone(monkeypatch):
    monkeypatch.setenv("STRIPE_API_KEY", "sk_test_trainer_proof")
    calls: List[Dict[str, Any]] = []
    monkeypatch.setattr("routes.trainer_billing_packages.stripe_client", lambda api_key=None: _FakeStripeClient(calls, "unpaid", "processing"))
    db = _FakeDB()
    db.trainer_package_purchases.rows.append(_stuck_bank_purchase())
    client, _ = _client(_admin(), db)
    r = client.post("/api/admin/billing/trainer-package-purchases/tpp-stuck/resync")
    assert r.status_code == 200 and r.json()["applied"] == "unchanged"
    assert db.trainer_package_purchases.rows[0]["status"] == "pending"
    assert db.trainer_package_billing_events.rows[0]["processing_status"] == "ignored"


def test_resync_refusals(monkeypatch):
    monkeypatch.setenv("STRIPE_API_KEY", "sk_test_trainer_proof")
    monkeypatch.setattr("routes.trainer_billing_packages.stripe_client", lambda api_key=None: _FakeStripeClient([], "paid", "succeeded"))
    db = _FakeDB()
    db.trainer_package_purchases.rows.append(_stuck_bank_purchase())
    db.trainer_package_purchases.rows.append(_stuck_bank_purchase(id="tpp-active", status="active"))
    db.trainer_package_purchases.rows.append(_stuck_bank_purchase(id="tpp-nosession", stripe_checkout_session_id=None))
    trainer_client, _ = _client(_trainer(), db)
    assert trainer_client.post("/api/admin/billing/trainer-package-purchases/tpp-stuck/resync").status_code == 403
    admin_client, _ = _client(_admin(), db)
    assert admin_client.post("/api/admin/billing/trainer-package-purchases/tpp-active/resync").status_code == 409
    assert admin_client.post("/api/admin/billing/trainer-package-purchases/tpp-nosession/resync").status_code == 409
    assert admin_client.post("/api/admin/billing/trainer-package-purchases/tpp-missing/resync").status_code == 404


# ---------------------------------------------------------------------------
# FF-14-R006: confirming a refund held at expiry (core.trainer_package_expiry), as cash
# ---------------------------------------------------------------------------

def _held(entries, **over):
    """A purchase whose expired credits are held as refund due (remaining 0)."""
    due = sum(e["credits"] for e in entries if e.get("state", "due") == "due")
    return _paid_purchase(status="depleted", lesson_credits_remaining=0, refund_due_credits=due,
                          refund_due=[{"state": "due", "refund_form": "cash", **e} for e in entries], **over)


def test_confirming_a_whole_unused_expired_package_refunds_in_full_with_the_fee(monkeypatch):
    monkeypatch.setenv("STRIPE_API_KEY", "sk_test_trainer_proof")
    calls: List[Dict[str, Any]] = []
    monkeypatch.setattr("routes.trainer_billing_packages.stripe_client", lambda api_key=None: _FakeStripeClient(calls))
    db = _FakeDB()
    db.trainer_package_purchases.rows.append(_held([{"id": "due-1", "credits": 10}]))
    client, _ = _client(_trainer(), db)
    preview = client.get("/api/trainer/package-purchases/tpp-r/refund-preview?refund_due_entry_id=due-1").json()
    assert preview["full_unused_package"] is True and preview["refund_cents"] == 16050 and preview["source"] == "refund_due"
    r = client.post("/api/trainer/package-purchases/tpp-r/refund",
                    json={"reason": "Credits expired; refunded per my terms", "refund_due_entry_id": "due-1", "lesson_credits": 1})
    assert r.status_code == 200, r.text
    assert calls[0]["params"]["amount"] == 16050 and calls[0]["params"]["reverse_transfer"] is True  # the entry's credits, not lesson_credits
    row = db.trainer_package_purchases.rows[0]
    assert (row["lesson_credits_remaining"], row["refund_due_credits"], row["refunded_credits"]) == (0, 0, 10)
    assert row["status"] == "refunded" and row["platform_fee_refunded_cents"] == 1050
    assert row["refund_due"][0]["state"] == "refunded" and row["refund_due"][0]["stripe_refund_id"] == "re_test_1"
    assert row["refunds"][0]["refund_due_entry_ids"] == ["due-1"]
    again = client.post("/api/trainer/package-purchases/tpp-r/refund", json={"reason": "again", "refund_due_entry_id": "due-1"})
    assert again.status_code == 409


def test_confirming_after_used_credits_keeps_the_fee_and_reverses_the_proceeds(monkeypatch):
    monkeypatch.setenv("STRIPE_API_KEY", "sk_test_trainer_proof")
    calls: List[Dict[str, Any]] = []
    monkeypatch.setattr("routes.trainer_billing_packages.stripe_client", lambda api_key=None: _FakeStripeClient(calls))
    db = _FakeDB()
    db.trainer_package_purchases.rows.append(_held([{"id": "due-7", "credits": 7}]))  # 3 of 10 used before expiry
    client, _ = _client(_trainer(), db)
    r = client.post("/api/trainer/package-purchases/tpp-r/refund", json={"reason": "Expired", "refund_due_entry_id": "due-7"})
    assert r.status_code == 200, r.text
    assert [c["kind"] for c in calls] == ["refund", "payment_intent_retrieve", "transfer_reversal"]
    assert calls[0]["params"]["amount"] == 10500 and calls[0]["params"]["refund_application_fee"] is False
    row = db.trainer_package_purchases.rows[0]
    assert row["refund_due_credits"] == 0 and row["platform_fee_retained_cents"] == 1050 and row["status"] == "refunded"


def test_held_cash_refunds_are_confirmed_together_so_option_c_sees_the_whole_package(monkeypatch):
    """Review: 9 credits held at expiry, then 1 returned by a lesson undo (a second entry).
    Nothing was used, so confirming refunds the whole package with the fee, in one refund."""
    monkeypatch.setenv("STRIPE_API_KEY", "sk_test_trainer_proof")
    calls: List[Dict[str, Any]] = []
    monkeypatch.setattr("routes.trainer_billing_packages.stripe_client", lambda api_key=None: _FakeStripeClient(calls))
    db = _FakeDB()
    db.trainer_package_purchases.rows.append(_held([{"id": "due-a", "credits": 9}, {"id": "due-b", "credits": 1}]))
    client, _ = _client(_trainer(), db)
    r = client.post("/api/trainer/package-purchases/tpp-r/refund", json={"reason": "Expired", "refund_due_entry_id": "due-b"})
    assert r.status_code == 200, r.text
    assert [c["kind"] for c in calls] == ["refund"]
    assert calls[0]["params"]["amount"] == 16050 and calls[0]["params"]["refund_application_fee"] is True
    row = db.trainer_package_purchases.rows[0]
    assert row["status"] == "refunded" and row["refund_due_credits"] == 0 and row["refunded_credits"] == 10
    assert [e["state"] for e in row["refund_due"]] == ["refunded", "refunded"]
    assert row["refunds"][0]["refund_due_entry_ids"] == ["due-a", "due-b"]


def test_a_cash_refund_due_is_confirmed_beside_entries_already_taken_as_account_credit(monkeypatch):
    """FF-14-R006 account credit: 5 expired credits were confirmed as account credit earlier
    (state "credited", counted in refunded_credits); the 2 held as cash still refund as cash."""
    monkeypatch.setenv("STRIPE_API_KEY", "sk_test_trainer_proof")
    calls: List[Dict[str, Any]] = []
    monkeypatch.setattr("routes.trainer_billing_packages.stripe_client", lambda api_key=None: _FakeStripeClient(calls))
    db = _FakeDB()
    db.trainer_package_purchases.rows.append(_held(
        [{"id": "due-cr", "credits": 5, "refund_form": "account_credit", "state": "credited", "credit_cents": 7500},
         {"id": "due-cash", "credits": 2}], refunded_credits=5))  # 3 of 10 used
    client, _ = _client(_trainer(), db)
    r = client.post("/api/trainer/package-purchases/tpp-r/refund", json={"reason": "Expired", "refund_due_entry_id": "due-cash"})
    assert r.status_code == 200, r.text
    assert calls[0]["params"]["amount"] == 3000 and calls[0]["params"]["refund_application_fee"] is False
    row = db.trainer_package_purchases.rows[0]
    assert (row["refund_due_credits"], row["refunded_credits"], row["status"]) == (0, 7, "refunded")
    assert [e["state"] for e in row["refund_due"]] == ["credited", "refunded"]


def test_a_claim_fails_if_held_credits_changed_after_the_read():
    """The effect claim pins refund_due / refund_due_credits / forfeited_credits: a credit
    returned (or an expiry applied) between the route's read and its claim is a 409."""
    import asyncio
    from fastapi import HTTPException as _HTTPException
    from core import financial_effect_claims as effects
    db = _FakeDB()
    row = _held([{"id": "due-a", "credits": 9}])
    db.trainer_package_purchases.rows.append(row)
    stale = {**row, "refund_due": [dict(e) for e in row["refund_due"]]}
    row["refund_due_credits"] = 10  # a lesson undo returned one more credit
    row["refund_due"] = row["refund_due"] + [{"id": "due-b", "credits": 1, "state": "due", "refund_form": "cash"}]
    with pytest.raises(_HTTPException) as caught:
        asyncio.run(effects.claim(db.trainer_package_purchases, stale, user={"id": "trainer-1"}, kind="refund"))
    assert caught.value.status_code == 409 and not row.get("financial_effect")


def test_confirmation_refusals():
    db = _FakeDB()
    db.trainer_package_purchases.rows.append(_held([{"id": "due-credit", "credits": 2, "refund_form": "account_credit"}]))
    client, _ = _client(_trainer(), db)
    for entry_id in ("due-credit", "no-such-entry"):
        r = client.post("/api/trainer/package-purchases/tpp-r/refund", json={"reason": "x", "refund_due_entry_id": entry_id})
        assert r.status_code == 409, r.text
        assert client.get(f"/api/trainer/package-purchases/tpp-r/refund-preview?refund_due_entry_id={entry_id}").status_code == 409
    # An ordinary refund still needs remaining credits; held ones are not reachable without the entry.
    assert client.post("/api/trainer/package-purchases/tpp-r/refund", json={"reason": "x"}).status_code == 409


def test_a_confirmation_sweeps_only_held_cash_and_records_the_set_up_front(monkeypatch):
    """#821 review Lows: held cash beside an account-credit entry and an already-refunded
    one; only the held cash is refunded, the intent receipt names the whole set before
    Stripe, and a held entry without an id is refused before any Stripe call."""
    monkeypatch.setenv("STRIPE_API_KEY", "sk_test_trainer_proof")
    calls: List[Dict[str, Any]] = []
    monkeypatch.setattr("routes.trainer_billing_packages.stripe_client", lambda api_key=None: _FakeStripeClient(calls))
    db = _FakeDB()
    row = _held([{"id": "due-a", "credits": 3}, {"id": "due-b", "credits": 2},
                 {"id": "due-credit", "credits": 1, "refund_form": "account_credit"},
                 {"id": "done", "credits": 4, "state": "refunded"}])
    db.trainer_package_purchases.rows.append(row)
    client, _ = _client(_trainer(), db)
    r = client.post("/api/trainer/package-purchases/tpp-r/refund", json={"reason": "Expired", "refund_due_entry_id": "due-a"})
    assert r.status_code == 200, r.text
    assert calls[0]["params"]["amount"] == 7500  # 5 of 10 credits' proceeds; the fee stays (not the whole package)
    states = {e["id"]: e["state"] for e in row["refund_due"]}
    assert states == {"due-a": "refunded", "due-b": "refunded", "due-credit": "due", "done": "refunded"}
    assert row["refund_due_credits"] == 1  # the account-credit entry is still held
    intent = next(e for e in row["financial_effects"] if e["kind"] == "refund")["observations"]["intent"]
    assert intent["refund_due_entry_ids"] == ["due-a", "due-b"]

    db2 = _FakeDB()
    db2.trainer_package_purchases.rows.append(_held([{"id": "due-x", "credits": 2}, {"credits": 1}]))
    client2, _ = _client(_trainer(), db2)
    calls.clear()
    assert client2.post("/api/trainer/package-purchases/tpp-r/refund",
                        json={"reason": "x", "refund_due_entry_id": "due-x"}).status_code == 409
    assert calls == []  # refused before Stripe

"""G1 — barn invoice collection via Stripe Connect (routes/billing.py's
barn Connect onboarding + owner checkout, routes/barn_invoice_payments.py's
webhook, and the /stripe-refund path this finally makes reachable).

Closes the founder-flagged gap that routes/billing.py's barn-invoicing tier
was bookkeeping-only while provider payments (#25) and trainer packages
(#26) moved real money. Same destination-charge + signature-verified-webhook
shape as those two.

No live Mongo, no live Stripe, no network — a fake DB + a fake Stripe
client, mirroring test_provider_payments.py / test_refund_void_credit_authority.py.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path
from datetime import datetime as _dt, timezone
from typing import Any, Dict, List

from fastapi import FastAPI
from fastapi.testclient import TestClient

os.environ.setdefault("MONGO_URL", "mongodb://localhost:27017/test")
os.environ.setdefault("DB_NAME", "equinesync_test")

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from core import provider_payments as pp  # noqa: E402
from core.helpers import clean, new_id  # noqa: E402
from core.minor_safety import MINOR_STATUS_MINOR_13_TO_17  # noqa: E402
from routes.barn_invoice_payments import build_router as build_webhook_router  # noqa: E402
from routes.billing import build_router as build_billing_router  # noqa: E402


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
        elif isinstance(expected, dict) and "$ne" in expected:
            if actual == expected["$ne"]:
                return False
        elif isinstance(expected, dict) and "$exists" in expected:
            present = key in doc
            if present != bool(expected["$exists"]):
                return False
        elif actual != expected:
            return False
    return True


def _project(doc: Dict[str, Any], projection: Dict[str, Any] | None) -> Dict[str, Any]:
    from copy import deepcopy
    if not projection:
        return deepcopy(doc)
    if projection == {"_id": 0}:
        return deepcopy({k: v for k, v in doc.items() if k != "_id"})
    included = {k for k, v in projection.items() if v}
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

    def batch_size(self, count):
        # All fake rows are already in memory. This wire-batch hint is chainable.
        return self

    def limit(self, count):
        self.rows = self.rows[:count] if count else self.rows
        return self

    def __aiter__(self):
        # Motor cursors are async-iterable; the recurring run uses `async for`.
        async def _gen():
            for row in await self.to_list():
                yield row
        return _gen()

    async def to_list(self, length=None, limit=None):
        max_rows = length if length is not None else limit
        selected = self.rows if max_rows is None else self.rows[:max_rows]
        return [_project(row, self.projection) for row in selected]


def _apply(row: Dict[str, Any], update: Dict[str, Any]) -> None:
    for key, value in (update or {}).get("$set", {}).items():
        target = row
        parts = key.split('.')
        for part in parts[:-1]:
            target = target.setdefault(part, {})
        target[parts[-1]] = value
    for key, value in (update or {}).get("$inc", {}).items():
        row[key] = (row.get(key) or 0) + value
    for key, value in (update or {}).get("$push", {}).items():
        row.setdefault(key, []).append(value)


class _Collection:
    def __init__(self, rows=None):
        self.rows = list(rows or [])

    async def find_one(self, query, projection=None, **kwargs):
        for row in self.rows:
            if _matches(row, query or {}):
                return _project(row, projection)
        return None

    def find(self, query=None, projection=None):
        return _Cursor([row for row in self.rows if _matches(row, query or {})], projection)

    async def insert_one(self, doc, **kwargs):
        if '_id' in doc and any(row.get('_id') == doc['_id'] for row in self.rows):
            from pymongo.errors import DuplicateKeyError
            raise DuplicateKeyError('duplicate mandatory Mongo identity')
        self.rows.append(dict(doc))

    async def update_one(self, query, update, upsert=False, **kwargs):
        for row in self.rows:
            if _matches(row, query or {}):
                _apply(row, update)
                return type("UpdateResult", (), {"matched_count": 1})()
        if upsert:
            doc = dict(query or {})
            _apply(doc, update)
            self.rows.append(doc)
        return type("UpdateResult", (), {"matched_count": 0})()

    async def delete_one(self, query):
        for i, row in enumerate(self.rows):
            if _matches(row, query or {}):
                del self.rows[i]
                return type("DeleteResult", (), {"deleted_count": 1})()
        return type("DeleteResult", (), {"deleted_count": 0})()

    async def find_one_and_update(self, query, update, return_document=False, **_):
        for row in self.rows:
            if _matches(row, query or {}):
                _apply(row, update)
                return _project(row, None)
        return None


class _FakeDB:
    def __init__(self):
        self.users = _Collection([])
        self.horses = _Collection([])
        self.riders = _Collection([])
        self.student_profiles = _Collection([])
        self.guardian_links = _Collection([])
        self.guardian_workflow_consents = _Collection([])
        self.barns = _Collection([])
        self.invoices = _Collection([])
        self.barn_invoice_billing_events = _Collection([])
        self.notifications = _Collection([])

    def __getattr__(self, name):
        # Collections the routes touch lazily (counters, invoice_quick_items,
        # provider_practices, ...) are created empty on first access, as Mongo would.
        if name.startswith("_"):
            raise AttributeError(name)
        coll = _Collection([])
        object.__setattr__(self, name, coll)
        return coll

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
        self.refunds = type("Refunds", (), {"create": self._refund_create})()

    def _account_create(self, params):
        self.calls.append({"kind": "account", "params": params})
        return _FakeStripeObj({"id": "acct_barn_1", "charges_enabled": False, "payouts_enabled": False})

    def _link_create(self, params):
        self.calls.append({"kind": "account_link", "params": params})
        return _FakeStripeObj({"url": "https://connect.stripe.com/setup/barn"})

    def _checkout_create(self, params, options=None):
        self.calls.append({"kind": "checkout_session", "params": params, "options": options})
        return _FakeStripeObj({"id": "cs_test_barn_1", "url": "https://checkout.stripe.com/c/test_barn"})

    def _refund_create(self, params, options=None):
        self.calls.append({"kind": "refund", "params": params, "options": options})
        return _FakeStripeObj({"id": "re_barn_" + str(sum(call["kind"] == "refund" for call in self.calls)), "status": "succeeded", "currency": "usd", "amount": params["amount"], "payment_intent": params.get("payment_intent"), "charge": params.get("charge")})


async def _list_collection(coll, query=None, sort_field=None, limit=500):  # unused by these routes
    return []


def _billing_client(user: Dict[str, Any], db: _FakeDB | None = None):
    fake_db = db or _FakeDB()
    # New invoice creation verifies a real, current adult recipient. Legacy
    # fixtures previously relied on writing an arbitrary owner string.
    if isinstance(fake_db, _FakeDB) and not any(r.get("id") == "owner-1" for r in fake_db.users.rows):
        fake_db.users.rows.append(_owner(minor_status="adult"))
    if isinstance(fake_db, _FakeDB) and not any(r.get("id") == "parent-1" for r in fake_db.users.rows):
        fake_db.users.rows.append(_owner(id="parent-1", role="parent", minor_status="adult"))

    async def get_current_user():
        return dict(user)

    app = FastAPI()
    app.include_router(build_billing_router(
        db=fake_db, get_current_user=get_current_user,
        list_collection=_list_collection, clean=clean, new_id=new_id,
    ), prefix="/api")
    from tests.invoice_aging_client import ReviewedInvoiceClient
    return ReviewedInvoiceClient(app), fake_db


def _webhook_client(db: _FakeDB):
    app = FastAPI()
    app.include_router(build_webhook_router(db=db), prefix="/api")
    return TestClient(app)


def _patch_stripe(monkeypatch, key="sk_test_barn_proof"):
    monkeypatch.setenv("STRIPE_API_KEY", key)
    monkeypatch.delenv("BARN_COLLECTED_INVOICE_PLATFORM_FEE_BPS", raising=False)
    monkeypatch.delenv("BARN_COLLECTED_INVOICE_PLATFORM_FEE_CAP_CENTS", raising=False)
    calls: List[Dict[str, Any]] = []
    monkeypatch.setattr("routes.billing.stripe_client", lambda api_key=None: _FakeStripeClient(calls))
    return calls


def _admin(**overrides):
    row = {"id": "admin-1", "role": "admin", "barn_id": "barn-1", "email": "admin@barn.test"}
    row.update(overrides)
    return row


def _owner(**overrides):
    row = {"id": "owner-1", "role": "horse_owner", "barn_id": "barn-1", "email": "owner@barn.test", "minor_status": "adult"}
    row.update(overrides)
    return row


def _onboarded_barn(**overrides):
    row = {"id": "barn-1", "name": "Willow Creek", "stripe_connect_account_id": "acct_barn_1",
           "stripe_connect_status": "active"}
    row.update(overrides)
    return row


def _invoice(**overrides):
    row = {"id": "inv-1", "barn_id": "barn-1", "owner_id": "owner-1", "total": 100.0, "status": "open", "due_date": "2026-10-14"}
    row.update(overrides)
    return row


# FF-33-R005 (#1614): an invoice is paid only by the amount it was charged, in usd, on a paid Session.
# A hand-made invoice carries what its checkout stored, and an event what Stripe sends for that Session.
_CHARGED = {"stripe_checkout_session_id": "cs_test_barn_1", "amount_charged_cents": 10500}
_PAID_SESSION = {"id": "cs_test_barn_1", "amount_total": 10500, "currency": "usd", "payment_status": "paid"}


# ---------------------------------------------------------------------------
# Barn Connect onboarding
# ---------------------------------------------------------------------------

def test_onboarding_requires_barn_management_role(monkeypatch):
    calls = _patch_stripe(monkeypatch)
    for role in ("horse_owner", "trainer", "groom"):
        client, _ = _billing_client(_admin(role=role))
        r = client.post("/api/billing/connect/onboarding-link")
        assert r.status_code == 403, (role, r.text)
    assert calls == []


def test_onboarding_creates_account_and_upserts_barns_row(monkeypatch):
    calls = _patch_stripe(monkeypatch)
    db = _FakeDB()  # no `barns` row yet — the upsert must create it
    client, _ = _billing_client(_admin(), db)

    r = client.post("/api/billing/connect/onboarding-link")

    assert r.status_code == 200, r.text
    assert r.json() == {"url": "https://connect.stripe.com/setup/barn", "stripe_connect_account_id": "acct_barn_1"}
    assert [c["kind"] for c in calls] == ["account", "account_link"]
    assert calls[0]["params"]["type"] == "express"
    assert calls[0]["params"]["metadata"] == {"equinesync_barn_id": "barn-1"}
    # D4 default for a barn: a business entity, unless told otherwise.
    assert calls[0]["params"]["business_type"] == "company"
    assert calls[1]["params"]["account"] == "acct_barn_1"
    barn = db.barns.rows[0]
    assert barn["id"] == "barn-1"
    assert barn["stripe_connect_account_id"] == "acct_barn_1"
    assert barn["stripe_connect_status"] == pp.CONNECT_STATUS_NOT_STARTED
    assert barn["stripe_connect_business_type"] == "company"
    assert barn["stripe_connect_created_by"] == "admin-1"


class _RefusingStripeClient(_FakeStripeClient):
    """Stripe refuses account creation when the live account is not a Connect platform."""
    def _account_create(self, params):
        import stripe
        self.calls.append({"kind": "account_refused"})
        raise stripe.StripeError("Your account cannot currently make live charges")


def test_onboarding_fails_closed_when_connect_platform_is_not_enabled(monkeypatch):
    """Stripe rejects accounts.create until the platform is enabled for Connect
    (cutover plan 4.2). The route answers 503 with a disclosure-safe message and
    upserts no barns row, instead of a bare 500 with the Stripe text."""
    monkeypatch.setenv("STRIPE_API_KEY", "sk_test_barn_proof")
    calls = []
    monkeypatch.setattr("routes.billing.stripe_client", lambda api_key=None: _RefusingStripeClient(calls))
    db = _FakeDB()
    client, _ = _billing_client(_admin(), db)

    r = client.post("/api/billing/connect/onboarding-link")

    assert r.status_code == 503, r.text
    assert "Stripe Connect platform" in r.json()["detail"]
    assert calls == [{"kind": "account_refused"}]
    assert all(not row.get("stripe_connect_account_id") for row in db.barns.rows)


def test_onboarding_accepts_individual_business_type(monkeypatch):
    calls = _patch_stripe(monkeypatch)
    db = _FakeDB()
    client, _ = _billing_client(_admin(role="barn_owner"), db)

    r = client.post("/api/billing/connect/onboarding-link", json={"business_type": "individual"})

    assert r.status_code == 200, r.text
    assert calls[0]["params"]["business_type"] == "individual"
    assert db.barns.rows[0]["stripe_connect_business_type"] == "individual"


def test_onboarding_reuses_existing_barn_account(monkeypatch):
    calls = _patch_stripe(monkeypatch)
    db = _FakeDB()
    db.barns.rows.append({"id": "barn-1", "stripe_connect_account_id": "acct_existing"})
    client, _ = _billing_client(_admin(role="barn_manager"), db)

    r = client.post("/api/billing/connect/onboarding-link")

    assert r.status_code == 200, r.text
    assert [c["kind"] for c in calls] == ["account_link"]  # no second account
    assert calls[0]["params"]["account"] == "acct_existing"
    assert len(db.barns.rows) == 1


def test_live_onboarding_requires_founder_readiness(monkeypatch):
    calls = _patch_stripe(monkeypatch, key="rk_live_barn_proof")
    monkeypatch.delenv("STRIPE_LIVE_BARN_INVOICES_ENABLED", raising=False)
    client, _ = _billing_client(_admin())

    r = client.post("/api/billing/connect/onboarding-link")

    assert r.status_code == 503, r.text
    assert calls == []


def test_live_onboarding_allowed_once_flag_is_on(monkeypatch):
    calls = _patch_stripe(monkeypatch, key="rk_live_barn_proof")
    monkeypatch.setenv("STRIPE_LIVE_BARN_INVOICES_ENABLED", "true")
    client, _ = _billing_client(_admin())

    r = client.post("/api/billing/connect/onboarding-link")

    assert r.status_code == 200, r.text
    assert [c["kind"] for c in calls] == ["account", "account_link"]


def test_connect_status_not_started_then_reflects_barn_row():
    client, db = _billing_client(_admin())
    body = client.get("/api/billing/connect/status").json()
    assert (body["status"], body["stripe_connect_account_id"]) == (pp.CONNECT_STATUS_NOT_STARTED, None)
    # F-27-2: the barn panel gets the same seven-state eligibility object as
    # the trainer and provider panels.
    assert body["payout_eligibility"]["status"] == "not_started"
    db.barns.rows.append(_onboarded_barn())
    body = client.get("/api/billing/connect/status").json()
    assert (body["status"], body["stripe_connect_account_id"]) == ("active", "acct_barn_1")
    assert "payout_eligibility" in body


def test_connect_status_requires_barn_management_role():
    client, _ = _billing_client(_owner())
    assert client.get("/api/billing/connect/status").status_code == 403


# ---------------------------------------------------------------------------
# Owner checkout
# ---------------------------------------------------------------------------

def test_checkout_404_for_someone_elses_invoice(monkeypatch):
    calls = _patch_stripe(monkeypatch)
    db = _FakeDB()
    db.barns.rows.append(_onboarded_barn())
    db.invoices.rows.append(_invoice(owner_id="owner-2"))
    client, _ = _billing_client(_owner(), db)

    r = client.post("/api/invoices/inv-1/checkout")

    assert r.status_code == 404
    assert calls == []


def test_checkout_409_when_barn_not_onboarded(monkeypatch):
    calls = _patch_stripe(monkeypatch)
    for barn_row in (None, {"id": "barn-1", "stripe_connect_account_id": "acct_barn_1", "stripe_connect_status": "pending"}):
        db = _FakeDB()
        if barn_row:
            db.barns.rows.append(barn_row)
        db.invoices.rows.append(_invoice())
        client, _ = _billing_client(_owner(), db)
        r = client.post("/api/invoices/inv-1/checkout")
        assert r.status_code == 409, (barn_row, r.text)
    assert calls == []


def test_checkout_rejects_non_payable_invoice(monkeypatch):
    calls = _patch_stripe(monkeypatch)
    for status in ("paid", "void", "refunded", "credit"):
        db = _FakeDB()
        db.barns.rows.append(_onboarded_barn())
        db.invoices.rows.append(_invoice(status=status))
        client, _ = _billing_client(_owner(), db)
        r = client.post("/api/invoices/inv-1/checkout")
        assert r.status_code == 409, (status, r.text)
    assert calls == []


def test_checkout_creates_destination_charge_session_with_the_platform_service_fee(monkeypatch):
    calls = _patch_stripe(monkeypatch)
    db = _FakeDB()
    db.barns.rows.append(_onboarded_barn())
    db.invoices.rows.append(_invoice(total=123.45))
    client, _ = _billing_client(_owner(), db)

    r = client.post("/api/invoices/inv-1/checkout")

    assert r.status_code == 200, r.text
    # FD-2026-09-28-39: 5% of $123.45 is $6.1725, rounded up to $6.18; the owner
    # pays $129.63 as one line and the barn receives $123.45 exactly.
    assert r.json() == {
        "url": "https://checkout.stripe.com/c/test_barn",
        "stripe_checkout_session_id": "cs_test_barn_1",
        "platform_fee_cents": 618,
        "amount_cents": 12963,
        "payment_rail": "card",
    }
    assert [c["kind"] for c in calls] == ["checkout_session"]
    params = calls[0]["params"]
    assert params["mode"] == "payment"
    assert params["payment_method_types"] == ["card"]
    assert params["line_items"][0]["price_data"]["unit_amount"] == 12963
    pid = params["payment_intent_data"]
    assert pid["transfer_data"] == {"destination": "acct_barn_1"}
    assert pid["application_fee_amount"] == 618
    assert pid["metadata"]["equinesync_invoice_id"] == "inv-1"
    assert params["metadata"]["equinesync_invoice_id"] == "inv-1"
    inv = db.invoices.rows[0]
    assert inv["stripe_checkout_session_id"] == "cs_test_barn_1"
    assert inv["stripe_destination_account_id"] == "acct_barn_1"
    assert inv["platform_fee_cents"] == 618 and inv["platform_service_fee_cents"] == 618
    assert inv["amount_charged_cents"] == 12963 and inv["buyer_price_cents"] == 12963
    assert inv["platform_fee_status"] == "pending_collection"  # charged only on collection
    assert inv["status"] == "open"  # only the webhook marks it paid
    assert inv["pricing_version"] == "fd39-fee-inclusive"


def test_checkout_overdue_invoice_is_still_payable(monkeypatch):
    _patch_stripe(monkeypatch)
    db = _FakeDB()
    db.barns.rows.append(_onboarded_barn())
    db.invoices.rows.append(_invoice(status="overdue"))
    client, _ = _billing_client(_owner(), db)
    assert client.post("/api/invoices/inv-1/checkout").status_code == 200


def test_checkout_applies_the_two_dollar_minimum_and_ignores_the_retired_env_rate(monkeypatch):
    calls = _patch_stripe(monkeypatch)
    monkeypatch.setenv("BARN_COLLECTED_INVOICE_PLATFORM_FEE_BPS", "100")  # the retired knob
    db = _FakeDB()
    db.barns.rows.append(_onboarded_barn())
    db.invoices.rows.append(_invoice(total=30.0))
    client, _ = _billing_client(_owner(), db)

    r = client.post("/api/invoices/inv-1/checkout")

    assert r.status_code == 200, r.text
    # 5% of $30 is $1.50; the $2.00 minimum applies (FD-2026-09-28-39).
    assert calls[0]["params"]["payment_intent_data"]["application_fee_amount"] == 200
    assert calls[0]["params"]["line_items"][0]["price_data"]["unit_amount"] == 3200
    assert db.invoices.rows[0]["platform_fee_cents"] == 200


def test_bank_transfer_checkout_prices_the_discount_out_of_the_fee(monkeypatch):
    calls = _patch_stripe(monkeypatch)
    db = _FakeDB()
    db.barns.rows.append(_onboarded_barn())
    db.invoices.rows.append(_invoice(total=800.0))
    client, _ = _billing_client(_owner(), db)
    r = client.post("/api/invoices/inv-1/checkout", json={"payment_rail": "bank_transfer"})
    assert r.status_code == 200, r.text
    params = calls[0]["params"]
    assert params["payment_method_types"] == ["us_bank_account"]
    # $800 + 5% = $840 regular price; 2% of $840 = $16.80 off, out of the fee: $823.20 paid, fee $23.20, barn nets $800.
    assert params["line_items"][0]["price_data"]["unit_amount"] == 82320
    assert params["payment_intent_data"]["application_fee_amount"] == 2320
    assert "4 business days" in params["custom_text"]["submit"]["message"]
    assert params["payment_method_options"] == {"us_bank_account": {"verification_method": "instant"}}  # F-26-7
    inv = db.invoices.rows[0]
    assert inv["payment_rail"] == "bank_transfer" and inv["settlement_status"] == "awaiting_authorization"
    assert inv["discount_cents"] == 1680


def test_bank_transfer_refused_when_its_live_flag_is_off(monkeypatch):
    calls = _patch_stripe(monkeypatch, key="sk_live_barn_proof")
    monkeypatch.setenv("STRIPE_LIVE_BARN_INVOICES_ENABLED", "true")
    monkeypatch.delenv("STRIPE_LIVE_BARN_INVOICE_ACH_ENABLED", raising=False)
    db = _FakeDB()
    db.barns.rows.append(_onboarded_barn())
    db.invoices.rows.append(_invoice(total=100.0))
    client, _ = _billing_client(_owner(), db)
    assert client.post("/api/invoices/inv-1/checkout", json={"payment_rail": "bank_transfer"}).status_code == 409
    assert calls == []
    assert [x["rail"] for x in client.get("/api/invoices/payment-options").json()["rails"]] == ["card"]


def test_live_checkout_requires_founder_readiness(monkeypatch):
    calls = _patch_stripe(monkeypatch, key="sk_live_barn_proof")
    monkeypatch.delenv("STRIPE_LIVE_BARN_INVOICES_ENABLED", raising=False)
    db = _FakeDB()
    db.barns.rows.append(_onboarded_barn())
    db.invoices.rows.append(_invoice())
    client, _ = _billing_client(_owner(), db)

    r = client.post("/api/invoices/inv-1/checkout")

    assert r.status_code == 503, r.text
    assert calls == []


def test_checkout_is_blocked_by_guardian_guard_for_unconsented_minor(monkeypatch):
    # The whole point of running _enforce_payment_guard here: collecting
    # money for a minor rider with no guardian consent on file must not
    # reach Stripe at all.
    calls = _patch_stripe(monkeypatch)
    db = _FakeDB()
    db.barns.rows.append(_onboarded_barn())
    db.horses.rows.append({"id": "horse-1", "barn_id": "barn-1", "owner_id": "owner-1", "rider_id": "rider-1"})
    db.riders.rows.append({"id": "rider-1", "barn_id": "barn-1", "minor_status": MINOR_STATUS_MINOR_13_TO_17})
    db.invoices.rows.append(_invoice(horse_id="horse-1"))
    client, _ = _billing_client(_owner(), db)

    r = client.post("/api/invoices/inv-1/checkout")

    assert r.status_code == 403, r.text
    assert calls == []
    assert "stripe_checkout_session_id" not in db.invoices.rows[0]


# ---------------------------------------------------------------------------
# Webhook
# ---------------------------------------------------------------------------

def test_webhook_checkout_completed_marks_paid_and_records_payment_intent(monkeypatch):
    monkeypatch.delenv("STRIPE_BARN_INVOICE_WEBHOOK_SECRET", raising=False)
    db = _FakeDB()
    db.invoices.rows.append(_invoice(**_CHARGED))
    client = _webhook_client(db)

    r = client.post("/api/webhook/stripe-barn-invoices", json={
        "id": "evt_1", "type": "checkout.session.completed",
        "data": {"object": {**_PAID_SESSION, "metadata": {"equinesync_invoice_id": "inv-1"}, "payment_intent": "pi_barn_1"}},
    })

    assert r.status_code == 200, r.text
    inv = db.invoices.rows[0]
    assert inv["status"] == "paid"
    assert inv["paid_via"] == "stripe_connect"
    assert inv["stripe_payment_intent_id"] == "pi_barn_1"
    assert inv["paid_at"]


def test_webhook_account_updated_syncs_barn_connect_status(monkeypatch):
    monkeypatch.delenv("STRIPE_BARN_INVOICE_WEBHOOK_SECRET", raising=False)
    db = _FakeDB()
    db.barns.rows.append(_onboarded_barn(stripe_connect_status="pending"))
    client = _webhook_client(db)

    r = client.post("/api/webhook/stripe-barn-invoices", json={
        "id": "evt_2", "type": "account.updated",
        "data": {"object": {"id": "acct_barn_1", "charges_enabled": True, "payouts_enabled": True}},
    })

    assert r.status_code == 200, r.text
    assert db.barns.rows[0]["stripe_connect_status"] == pp.CONNECT_STATUS_ACTIVE


def test_webhook_account_updated_writes_barn_payout_eligibility(monkeypatch):
    """F-27-2 (Directive 27): the barn handler runs the same KYC-1 sync as
    trainers and providers, so a barn carries the seven-state eligibility
    object and not only the legacy four-value status."""
    monkeypatch.delenv("STRIPE_BARN_INVOICE_WEBHOOK_SECRET", raising=False)
    db = _FakeDB()
    db.barns.rows.append(_onboarded_barn(stripe_connect_status="pending"))
    client = _webhook_client(db)

    r = client.post("/api/webhook/stripe-barn-invoices", json={
        "id": "evt_kyc_1", "type": "account.updated",
        "data": {"object": {"id": "acct_barn_1", "object": "account", "charges_enabled": True,
                            "payouts_enabled": True, "details_submitted": True,
                            "requirements": {"currently_due": [], "past_due": [], "eventually_due": [],
                                             "pending_verification": [], "disabled_reason": None}}},
    })

    assert r.status_code == 200, r.text
    barn = db.barns.rows[0]
    assert barn["stripe_connect_status"] == pp.CONNECT_STATUS_ACTIVE
    elig = barn["payout_eligibility"]
    assert elig["details_submitted"] is True
    assert elig["stripe_status"] == "eligible"
    assert elig["currently_due"] == [] and elig["past_due"] == []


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
    monkeypatch.setenv("STRIPE_BARN_INVOICE_WEBHOOK_SECRET", "whsec_platform_endpoint")
    monkeypatch.setenv("STRIPE_BARN_INVOICE_CONNECT_WEBHOOK_SECRET", "whsec_connect_endpoint")
    monkeypatch.setenv("STRIPE_API_KEY", "sk_test_webhook_proof")
    db = _FakeDB()
    db.barns.rows.append(_onboarded_barn(stripe_connect_status="pending"))
    client = _webhook_client(db)
    payload = json.dumps({"id": "evt_connect_1", "object": "event", "type": "account.updated",
                          "data": {"object": {"id": "acct_barn_1", "charges_enabled": True, "payouts_enabled": True}}}).encode()

    r = client.post("/api/webhook/stripe-barn-invoices", content=payload,
                    headers={"Stripe-Signature": _stripe_signature(payload, "whsec_connect_endpoint"),
                             "Content-Type": "application/json"})
    assert r.status_code == 200, r.text
    assert db.barns.rows[0]["stripe_connect_status"] == pp.CONNECT_STATUS_ACTIVE

    other = payload.replace(b"evt_connect_1", b"evt_connect_2")
    unknown = client.post("/api/webhook/stripe-barn-invoices", content=other,
                          headers={"Stripe-Signature": _stripe_signature(other, "whsec_unrelated"),
                                   "Content-Type": "application/json"})
    assert unknown.status_code == 400
    assert len(db.barn_invoice_billing_events.rows) == 1


def test_webhook_is_idempotent_on_duplicate_event_id(monkeypatch):
    monkeypatch.delenv("STRIPE_BARN_INVOICE_WEBHOOK_SECRET", raising=False)
    db = _FakeDB()
    db.invoices.rows.append(_invoice(**_CHARGED))
    client = _webhook_client(db)
    body = {
        "id": "evt_dup", "type": "checkout.session.completed",
        "data": {"object": {**_PAID_SESSION, "metadata": {"equinesync_invoice_id": "inv-1"}, "payment_intent": "pi_barn_1"}},
    }
    assert client.post("/api/webhook/stripe-barn-invoices", json=body).json() == {"ok": True}
    assert client.post("/api/webhook/stripe-barn-invoices", json=body).json() == {"ok": True, "duplicate": True}
    assert len(db.barn_invoice_billing_events.rows) == 1


def test_webhook_ledger_row_records_outcome_and_object(monkeypatch):
    """F-25-5 (27 Sep 2026): the barn ledger carries the processing record."""
    monkeypatch.delenv("STRIPE_BARN_INVOICE_WEBHOOK_SECRET", raising=False)
    db = _FakeDB()
    db.invoices.rows.append(_invoice(**{**_CHARGED, "stripe_checkout_session_id": "cs_b"}))
    client = _webhook_client(db)
    r = client.post("/api/webhook/stripe-barn-invoices", json={
        "id": "evt_led", "type": "checkout.session.completed", "account": "acct_barn",
        "data": {"object": {**_PAID_SESSION, "id": "cs_b", "object": "checkout.session",
                            "metadata": {"equinesync_invoice_id": "inv-1"}, "payment_intent": "pi_barn_1"}},
    })
    assert r.status_code == 200
    row = db.barn_invoice_billing_events.rows[0]
    assert row["processing_status"] == "ok" and row["summary"] == "invoice_paid inv-1"
    assert row["resource_id"] == "inv-1" and row["account"] == "acct_barn"
    assert row["object_id"] == "cs_b" and row["object_type"] == "checkout.session"


def test_webhook_failed_delivery_is_recorded_and_replayable(monkeypatch):
    monkeypatch.delenv("STRIPE_BARN_INVOICE_WEBHOOK_SECRET", raising=False)
    from routes import barn_invoice_payments as module
    calls = {"n": 0}
    real = module.connect_status_from_account

    def flaky(obj):
        calls["n"] += 1
        if calls["n"] == 1:
            raise KeyError("capabilities")
        return real(obj)

    monkeypatch.setattr(module, "connect_status_from_account", flaky)
    db = _FakeDB()
    db.barns.rows.append({"id": "barn-1", "stripe_connect_account_id": "acct_b1", "stripe_connect_status": "pending"})
    client = _webhook_client(db)
    body = {"id": "evt_fail", "type": "account.updated",
            "data": {"object": {"id": "acct_b1", "object": "account", "charges_enabled": True, "payouts_enabled": True}}}

    assert client.post("/api/webhook/stripe-barn-invoices", json=body).status_code == 500
    row = db.barn_invoice_billing_events.rows[0]
    assert row["processing_status"] == "failed" and row["last_error_class"] == "KeyError"
    assert db.barns.rows[0]["stripe_connect_status"] == "pending"

    assert client.post("/api/webhook/stripe-barn-invoices", json=body).json() == {"ok": True}
    assert row["processing_status"] == "ok" and row["retry_count"] == 1
    assert row["summary"] == "account_synced acct_b1" and db.barns.rows[0]["stripe_connect_status"] == "active"

    assert client.post("/api/webhook/stripe-barn-invoices", json=body).json() == {"ok": True, "duplicate": True}
    assert calls["n"] == 2 and len(db.barn_invoice_billing_events.rows) == 1


def test_webhook_rejects_bad_signature_when_secret_configured(monkeypatch):
    monkeypatch.setenv("STRIPE_BARN_INVOICE_WEBHOOK_SECRET", "whsec_test")
    monkeypatch.setenv("STRIPE_API_KEY", "sk_test_barn_proof")
    db = _FakeDB()
    client = _webhook_client(db)

    r = client.post("/api/webhook/stripe-barn-invoices", json={"id": "evt_x", "type": "checkout.session.completed"},
                    headers={"Stripe-Signature": "t=1,v1=bogus"})

    assert r.status_code == 400
    assert db.barn_invoice_billing_events.rows == []


# ---------------------------------------------------------------------------
# End to end: checkout -> webhook -> /stripe-refund is now reachable
# ---------------------------------------------------------------------------

def test_connect_collected_invoice_can_be_stripe_refunded_with_transfer_reversal(monkeypatch):
    calls = _patch_stripe(monkeypatch)
    db = _FakeDB()
    db.barns.rows.append(_onboarded_barn())
    db.invoices.rows.append(_invoice(total=100.0))
    owner_client, _ = _billing_client(_owner(), db)

    assert owner_client.post("/api/invoices/inv-1/checkout").status_code == 200
    _webhook_client(db).post("/api/webhook/stripe-barn-invoices", json={
        "id": "evt_1", "type": "checkout.session.completed",
        "data": {"object": {"id": db.invoices.rows[0]["stripe_checkout_session_id"], "currency": "usd", "payment_status": "paid", "amount_total": db.invoices.rows[0]["amount_charged_cents"], "metadata": {"equinesync_invoice_id": "inv-1"}, "payment_intent": "pi_barn_1"}},
    })
    assert db.invoices.rows[0]["status"] == "paid"

    admin_client, _ = _billing_client(_admin(), db)
    r = admin_client.post("/api/invoices/inv-1/stripe-refund", json={"amount": 40})

    assert r.status_code == 200, r.text
    refund = [c for c in calls if c["kind"] == "refund"][0]
    assert refund["params"]["payment_intent"] == "pi_barn_1"
    assert refund["params"]["amount"] == 4000
    # Destination charge -> the barn's transfer and the platform fee both
    # come back, or the books don't balance (#27's reasoning, applied here).
    assert refund["params"]["reverse_transfer"] is True
    assert refund["params"]["refund_application_fee"] is True
    assert refund["options"]["idempotency_key"] == "invoice-refund:inv-1:0:4000"
    inv = db.invoices.rows[0]
    assert inv["status"] == "partially_refunded"
    assert inv["refunded_amount"] == 40.0
    assert inv["refunds"][0]["id"] == "re_barn_1"


def test_stripe_refund_without_connect_collection_does_not_reverse_transfer(monkeypatch):
    # An invoice that carries a payment intent but was NOT collected through
    # the barn's Connected Account has no transfer to reverse — #14's
    # original behaviour is preserved for that (hypothetical) shape.
    calls = _patch_stripe(monkeypatch)
    db = _FakeDB()
    db.invoices.rows.append(_invoice(status="paid", stripe_payment_intent_id="pi_direct"))
    client, _ = _billing_client(_admin(), db)

    r = client.post("/api/invoices/inv-1/stripe-refund", json={})

    assert r.status_code == 200, r.text
    refund = [c for c in calls if c["kind"] == "refund"][0]
    assert "reverse_transfer" not in refund["params"]
    assert "refund_application_fee" not in refund["params"]


def test_stripe_refund_still_409s_before_any_collection_has_happened(monkeypatch):
    # The pre-slice state, preserved: no payment reference -> 409, not a
    # Stripe call against nothing.
    calls = _patch_stripe(monkeypatch)
    db = _FakeDB()
    db.invoices.rows.append(_invoice(status="paid"))
    client, _ = _billing_client(_admin(), db)

    r = client.post("/api/invoices/inv-1/stripe-refund", json={})

    assert r.status_code == 409, r.text
    assert calls == []


def _bank_invoice_row(**over):
    row = _invoice(total=800.0, payment_rail="bank_transfer", settlement_status="processing", platform_fee_cents=2320,
                   platform_fee_status="pending_collection", amount_charged_cents=82320, stripe_destination_account_id="acct_barn_1")
    row.update(over)
    return row


def _session_event(event_id, event_type, **obj):
    o = {"id": "cs_ach", "object": "checkout.session", "metadata": {"equinesync_invoice_id": "inv-1"}, "payment_intent": "pi_ach",
         "amount_total": 82320, "currency": "usd"}  # FF-33-R005: what _bank_invoice_row was charged
    o.update(obj)
    return {"id": event_id, "type": event_type, "data": {"object": o}}


def test_bank_transfer_completed_event_does_not_mark_the_invoice_paid(monkeypatch):
    monkeypatch.delenv("STRIPE_BARN_INVOICE_WEBHOOK_SECRET", raising=False)
    db = _FakeDB()
    db.invoices.rows.append(_bank_invoice_row(settlement_status="awaiting_authorization"))
    client = _webhook_client(db)
    assert client.post("/api/webhook/stripe-barn-invoices", json=_session_event("evt_b1", "checkout.session.completed", payment_status="unpaid")).status_code == 200
    inv = db.invoices.rows[0]
    assert inv["status"] == "open" and inv["settlement_status"] == "processing"
    assert inv["platform_fee_status"] == "pending_collection"
    assert db.barn_invoice_billing_events.rows[0]["summary"] == "invoice_awaiting_settlement inv-1"


def test_async_payment_succeeded_marks_paid_settled_and_collects_the_fee(monkeypatch):
    monkeypatch.delenv("STRIPE_BARN_INVOICE_WEBHOOK_SECRET", raising=False)
    db = _FakeDB()
    db.invoices.rows.append(_bank_invoice_row())
    client = _webhook_client(db)
    assert client.post("/api/webhook/stripe-barn-invoices", json=_session_event("evt_b2", "checkout.session.async_payment_succeeded", payment_status="paid")).status_code == 200
    inv = db.invoices.rows[0]
    assert inv["status"] == "paid" and inv["settlement_status"] == "settled" and inv["paid_via"] == "stripe_connect"
    assert inv["platform_fee_status"] == "collected" and inv["platform_fee_collected_cents"] == 2320


def test_async_payment_failed_leaves_the_invoice_open_and_records_the_returned_fee(monkeypatch):
    monkeypatch.delenv("STRIPE_BARN_INVOICE_WEBHOOK_SECRET", raising=False)
    db = _FakeDB()
    db.invoices.rows.append(_bank_invoice_row())
    client = _webhook_client(db)
    assert client.post("/api/webhook/stripe-barn-invoices", json=_session_event("evt_b3", "checkout.session.async_payment_failed", payment_status="unpaid")).status_code == 200
    inv = db.invoices.rows[0]
    assert inv["status"] == "open" and inv["settlement_status"] == "returned"
    assert inv["returned_payment_fee_due_cents"] == 2500 and inv["platform_fee_status"] == "pending_collection"
    note = db.notifications.rows[0]
    assert note["event_type"] == "invoice.payment_returned" and "$25.00" in note["summary"]


# ---------------------------------------------------------------- founder notes 30 Sep 2026: drafts, numbers, send, viewed, quick items

def _invoice_body(**over):
    body = {"owner_id": "owner-1", "horse_id": None, "items": [{"description": "Daily Stall Board", "quantity": 1, "unit_amount": 25.0, "amount": 25.0}],
            "due_date": "2026-10-09", "notes": None}
    body.update(over)
    return body


def test_create_assigns_a_per_barn_invoice_number_and_issue_date():
    db = _FakeDB()
    client, _ = _billing_client(_admin(), db)
    first = client.post("/api/invoices", json=_invoice_body()).json()
    second = client.post("/api/invoices", json=_invoice_body(status="draft")).json()
    assert (first["invoice_number"], second["invoice_number"]) == ("INV-0001", "INV-0002")
    assert first["issue_date"] == _dt.now(timezone.utc).date().isoformat()
    assert first["sent_at"] is None and first["viewed_at"] is None
    assert second["status"] == "draft"


def test_owner_list_hides_drafts_and_staff_list_carries_names_and_delivery_state():
    db = _FakeDB()
    db.users.rows.append({"id": "owner-1", "full_name": "Rian Ray", "email": "o@example.test", "role": "horse_owner", "barn_id": "barn-1", "minor_status": "adult"})
    db.horses.rows.append({"id": "horse-1", "name": "Valencia", "barn_id": "barn-1", "owner_id": "owner-1"})
    staff, _ = _billing_client(_admin(), db)
    staff.post("/api/invoices", json=_invoice_body(horse_id="horse-1"))
    staff.post("/api/invoices", json=_invoice_body(status="draft"))
    owner, _ = _billing_client(_owner(id="owner-1"), db)

    owner_rows = owner.get("/api/invoices").json()
    staff_rows = staff.get("/api/invoices").json()

    assert [r["status"] for r in owner_rows] == ["open"]
    assert {r["delivery_state"] for r in staff_rows} == {"open", "draft"}
    sent_row = next(r for r in staff_rows if r["status"] == "open")
    assert (sent_row["owner_name"], sent_row["horse_name"]) == ("Rian Ray", "Valencia")


def test_send_opens_a_draft_notifies_the_owner_and_viewed_marks_it(monkeypatch):
    db = _FakeDB()
    db.users.rows.append({"id": "owner-1", "full_name": "Rian Ray", "email": "o@example.test", "role": "horse_owner", "barn_id": "barn-1",
                          "email_verified": True, "minor_status": "adult"})
    db.barns.rows.append({"id": "barn-1", "name": "Pilot Stable"})
    sent = []
    import routes.billing as billing_module
    async def fake_send(address, subject, template=None, variables=None, **_):
        sent.append({"to": address, "subject": subject, "template": template, "vars": variables})
        return {"status": "sent", "id": "synthetic-accepted-not-delivered", "dev": False}
    monkeypatch.setattr(billing_module, "mailer_send", fake_send)
    staff, _ = _billing_client(_admin(), db)
    draft = staff.post("/api/invoices", json=_invoice_body(status="draft", issue_date="2026-09-25")).json()

    r = staff.post(f"/api/invoices/{draft['id']}/send", json={"issue_date": "2026-10-01"})

    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "open" and body["sent_at"] and body["issue_date"] == "2026-10-01"
    assert body["delivery_state"] == "sent"
    assert body["delivery"]["inbox"] is True
    assert [n["event_type"] for n in db.notifications.rows] == ["barn_invoice.sent"]
    assert db.notifications.rows[0]["user_id"] == "owner-1"
    if sent:  # delivered when the chokepoint resolved the adult owner's address
        assert sent[0]["template"] == "barn_invoice_notice" and sent[0]["vars"]["barn_name"] == "Pilot Stable"

    owner, _ = _billing_client(_owner(id="owner-1"), db)
    v = owner.post(f"/api/invoices/{draft['id']}/viewed")
    assert v.status_code == 200 and v.json()["viewed_at"]
    assert staff.get("/api/invoices").json()[0]["delivery_state"] == "viewed"


def test_send_refuses_a_paid_invoice_and_viewed_refuses_a_draft():
    db = _FakeDB()
    staff, _ = _billing_client(_admin(), db)
    paid = staff.post("/api/invoices", json=_invoice_body(status="paid")).json()
    assert staff.post(f"/api/invoices/{paid['id']}/send").status_code == 409
    draft = staff.post("/api/invoices", json=_invoice_body(status="draft")).json()
    owner, _ = _billing_client(_owner(id="owner-1"), db)
    assert owner.post(f"/api/invoices/{draft['id']}/viewed").status_code == 404
    assert owner.post(f"/api/invoices/{paid['id']}/send").status_code == 403


def test_quick_items_crud_is_barn_scoped_staff_only():
    db = _FakeDB()
    staff, _ = _billing_client(_admin(), db)
    owner, _ = _billing_client(_owner(id="owner-1"), db)
    assert owner.get("/api/invoices/quick-items").status_code == 403
    r = staff.post("/api/invoices/quick-items", json={"description": "Daily Stall Board", "unit_amount": 25})
    assert r.status_code == 200, r.text
    item = r.json()
    assert item["unit_amount"] == 25.0 and item["barn_id"] == "barn-1"
    assert [i["description"] for i in staff.get("/api/invoices/quick-items").json()] == ["Daily Stall Board"]
    assert staff.delete(f"/api/invoices/quick-items/{item['id']}").status_code == 200
    assert staff.get("/api/invoices/quick-items").json() == []
    assert staff.delete(f"/api/invoices/quick-items/{item['id']}").status_code == 404


def test_webhook_records_a_barn_payout_once_and_the_status_route_shows_it(monkeypatch):
    """F-27-7 (2 Oct 2026): the barn's payouts are recorded against the barn and
    shown on its payouts panel; the same event delivered twice writes once."""
    monkeypatch.delenv("STRIPE_BARN_INVOICE_WEBHOOK_SECRET", raising=False)
    db = _FakeDB()
    db.barns.rows.append(_onboarded_barn())
    client = _webhook_client(db)
    event = {"id": "evt_po_1", "type": "payout.paid", "account": "acct_barn_1",
             "data": {"object": {"id": "po_barn_1", "object": "payout", "amount": 2500, "currency": "usd",
                                 "status": "paid", "arrival_date": 1790000000, "created": 1789990000,
                                 "method": "standard", "type": "bank_account", "automatic": True}}}

    assert client.post("/api/webhook/stripe-barn-invoices", json=event).status_code == 200
    assert client.post("/api/webhook/stripe-barn-invoices", json=event).status_code == 200

    rows = db.provider_payouts.rows
    assert len(rows) == 1
    assert (rows[0]["owner_kind"], rows[0]["owner_id"], rows[0]["amount_cents"], rows[0]["status"]) == ("barn", "barn-1", 2500, "paid")
    staff, _ = _billing_client(_admin(), db)
    last = staff.get("/api/billing/connect/status").json()["payouts"]["last"]
    assert (last["id"], last["amount_cents"]) == ("po_barn_1", 2500)
# ---------------------------------------------------------------- barn service catalogue (approved 27 Sep 2026)

def _recurring_client(user: Dict[str, Any], db: _FakeDB):
    from routes.recurring_charges import build_router as build_recurring_router

    async def get_current_user():
        return dict(user)

    app = FastAPI()
    app.include_router(build_recurring_router(db=db, get_current_user=get_current_user, clean=clean, new_id=new_id), prefix="/api")
    return TestClient(app)


def test_catalogue_items_have_a_kind_a_price_history_and_retire_rather_than_delete():
    db = _FakeDB()
    staff, _ = _billing_client(_admin(), db)
    owner, _ = _billing_client(_owner(id="owner-1"), db)
    assert owner.get("/api/billing/catalog").status_code == 403

    item = staff.post("/api/billing/catalog", json={"description": "Blanketing", "unit_amount": 25, "billing_kind": "recurring"}).json()
    assert (item["billing_kind"], item["active"], item["unit_amount"]) == ("recurring", True, 25.0)
    assert len(item["price_history"]) == 1

    repriced = staff.patch(f"/api/billing/catalog/{item['id']}", json={"unit_amount": 30}).json()
    assert repriced["unit_amount"] == 30.0
    assert [h["unit_amount"] for h in repriced["price_history"]] == [25.0, 30.0]

    retired = staff.patch(f"/api/billing/catalog/{item['id']}", json={"active": False}).json()
    assert retired["active"] is False
    assert staff.get("/api/billing/catalog").json() == []
    assert staff.get("/api/invoices/quick-items").json() == []
    assert [i["id"] for i in staff.get("/api/billing/catalog?include_inactive=true").json()] == [item["id"]]
    assert len(db.invoice_quick_items.rows) == 1  # retired, not deleted
    assert staff.patch("/api/billing/catalog/nope", json={"unit_amount": 1}).status_code == 404


def test_a_board_level_stays_monthly_whichever_field_a_change_carries():
    """PATCH used to check "a board level is a monthly item" only when the
    request carried category, so billing_kind alone could make a board item
    per_occurrence while recurring charges still billed it as board (31 Oct)."""
    db = _FakeDB()
    staff, _ = _billing_client(_admin(), db)
    board = staff.post("/api/billing/catalog", json={"description": "Full board", "unit_amount": 900,
                                                     "billing_kind": "recurring", "category": "board"}).json()
    # Kind alone, then category alone: each judged on the merged item.
    r = staff.patch(f"/api/billing/catalog/{board['id']}", json={"billing_kind": "per_occurrence"})
    assert r.status_code == 422 and r.json()["detail"] == "A board level is a monthly item"
    lesson = staff.post("/api/billing/catalog", json={"description": "Lesson", "unit_amount": 60,
                                                      "billing_kind": "per_occurrence"}).json()
    r = staff.patch(f"/api/billing/catalog/{lesson['id']}", json={"category": "board"})
    assert r.status_code == 422
    stored = {row["id"]: row for row in db.invoice_quick_items.rows}
    assert (stored[board["id"]]["billing_kind"], stored[board["id"]]["category"]) == ("recurring", "board")
    assert stored[lesson["id"]].get("category") is None

    # The legitimate orders: leave board first, then change the kind; become
    # monthly first, then join board; or both in one request.
    assert staff.patch(f"/api/billing/catalog/{board['id']}", json={"category": "none"}).status_code == 200
    moved = staff.patch(f"/api/billing/catalog/{board['id']}", json={"billing_kind": "per_occurrence"})
    assert moved.status_code == 200 and moved.json()["billing_kind"] == "per_occurrence"
    assert staff.patch(f"/api/billing/catalog/{lesson['id']}", json={"billing_kind": "recurring"}).status_code == 200
    joined = staff.patch(f"/api/billing/catalog/{lesson['id']}", json={"category": "board"})
    assert joined.status_code == 200 and joined.json()["category"] == "board"
    both = staff.patch(f"/api/billing/catalog/{board['id']}", json={"billing_kind": "recurring", "category": "board"})
    assert both.status_code == 200 and (both.json()["billing_kind"], both.json()["category"]) == ("recurring", "board")
    # Changes that touch neither field still pass on a board item.
    assert staff.patch(f"/api/billing/catalog/{board['id']}", json={"unit_amount": 950}).status_code == 200


def test_a_catalogue_price_change_applies_forward_to_the_recurring_run(monkeypatch):
    """The recurring charge carries the catalogue reference; the monthly run
    bills the item's current name and price, numbers the invoice, marks it sent
    and tells the owner. A second run for the same month generates nothing."""
    db = _FakeDB()
    db.users.rows.append({"id": "owner-1", "full_name": "Rian Ray", "email": "o@example.test", "role": "horse_owner",
                          "barn_id": "barn-1", "email_verified": True, "minor_status": "adult"})
    db.horses.rows.append({"id": "horse-1", "name": "Valencia", "barn_id": "barn-1", "owner_id": "owner-1"})
    db.barns.rows.append({"id": "barn-1", "name": "Pilot Stable"})
    import routes.billing as billing_module
    async def fake_send(*a, **k):
        return {"ok": True}
    monkeypatch.setattr(billing_module, "mailer_send", fake_send)
    staff, _ = _billing_client(_admin(), db)
    recurring = _recurring_client(_admin(), db)

    item = staff.post("/api/billing/catalog", json={"description": "Blanketing", "unit_amount": 25, "billing_kind": "recurring"}).json()
    today = _dt.now(timezone.utc).date()
    r = recurring.post("/api/recurring-charges", json={
        "owner_id": "owner-1", "horse_id": "horse-1", "description": "Monthly add-ons",
        "items": [{"description": "Blanketing", "quantity": 1, "unit_amount": 25, "catalog_item_id": item["id"]}],
        "day_of_month": 1, "start_date": today.replace(day=1).isoformat(), "due_days": 7,
    })
    assert r.status_code == 200, r.text
    assert r.json()["items"][0]["catalog_item_id"] == item["id"]

    staff.patch(f"/api/billing/catalog/{item['id']}", json={"unit_amount": 30, "description": "Blanketing (winter)"})
    run = recurring.post("/api/admin/recurring-charges/run", json={})

    assert run.status_code == 200, run.text
    assert run.json()["generated_count"] == 1
    inv = db.invoices.rows[0]
    assert (inv["total"], inv["items"][0]["description"], inv["items"][0]["unit_amount"]) == (30.0, "Blanketing (winter)", 30.0)
    assert inv["invoice_number"] == "INV-0001" and inv["sent_at"] and inv["issue_date"] == today.replace(day=1).isoformat()
    assert inv["source"] == "recurring" and inv["status"] == "open"
    assert [n["event_type"] for n in db.notifications.rows] == ["barn_invoice.sent"]
    # the stored template is untouched: the reference, not a copied price, drives the next run
    assert db.recurring_charges.rows[0]["items"][0]["unit_amount"] == 25
    again = recurring.post("/api/admin/recurring-charges/run", json={}).json()
    assert (again["generated_count"], len(db.invoices.rows)) == (0, 1)


def test_a_retired_catalogue_item_leaves_the_recurring_line_as_stored(monkeypatch):
    monkeypatch.setenv("RESEND_API_KEY", "")
    db = _FakeDB()
    db.users.rows.append({"id": "owner-1", "full_name": "Rian Ray", "email": "o@example.test", "role": "horse_owner", "barn_id": "barn-1", "minor_status": "adult"})
    staff, _ = _billing_client(_admin(), db)
    recurring = _recurring_client(_admin(), db)
    item = staff.post("/api/billing/catalog", json={"description": "Individual turnout", "unit_amount": 40, "billing_kind": "recurring"}).json()
    today = _dt.now(timezone.utc).date()
    recurring.post("/api/recurring-charges", json={
        "owner_id": "owner-1", "description": "Turnout",
        "items": [{"description": "Individual turnout", "quantity": 1, "unit_amount": 40, "catalog_item_id": item["id"]}],
        "day_of_month": 1, "start_date": today.replace(day=1).isoformat(), "due_days": 0,
    })
    staff.patch(f"/api/billing/catalog/{item['id']}", json={"unit_amount": 55})
    staff.patch(f"/api/billing/catalog/{item['id']}", json={"active": False})

    recurring.post("/api/admin/recurring-charges/run", json={})

    assert db.invoices.rows[0]["total"] == 40.0


# ---------------------------------------------------------------- board level moves (approved 27 Sep 2026)

def _board_setup(monkeypatch):
    from datetime import timedelta
    db = _FakeDB()
    db.users.rows.append({"id": "owner-1", "full_name": "Rian Ray", "email": "o@example.test", "role": "horse_owner",
                          "barn_id": "barn-1", "email_verified": True, "minor_status": "adult"})
    db.horses.rows.append({"id": "horse-1", "name": "Valencia", "barn_id": "barn-1", "owner_id": "owner-1"})
    db.barns.rows.append({"id": "barn-1", "name": "Pilot Stable"})
    import routes.billing as billing_module
    async def fake_send(*a, **k):
        return {"ok": True}
    monkeypatch.setattr(billing_module, "mailer_send", fake_send)
    staff, _ = _billing_client(_admin(), db)
    recurring = _recurring_client(_admin(), db)
    stall = staff.post("/api/billing/catalog", json={"description": "Stall board", "unit_amount": 650, "billing_kind": "recurring", "category": "board"}).json()
    pasture = staff.post("/api/billing/catalog", json={"description": "Pasture board", "unit_amount": 400, "billing_kind": "recurring", "category": "board"}).json()
    blanket = staff.post("/api/billing/catalog", json={"description": "Blanketing", "unit_amount": 25, "billing_kind": "recurring"}).json()
    today = _dt.now(timezone.utc).date()
    return db, staff, recurring, stall, pasture, blanket, today, timedelta


def _board_charge(recurring, stall, blanket, today):
    r = recurring.post("/api/recurring-charges", json={
        "owner_id": "owner-1", "horse_id": "horse-1", "description": "Board and add-ons",
        "items": [{"description": "Stall board", "quantity": 1, "unit_amount": 650, "catalog_item_id": stall["id"]},
                  {"description": "Blanketing", "quantity": 1, "unit_amount": 25, "catalog_item_id": blanket["id"]}],
        "day_of_month": 1, "start_date": today.replace(day=1).isoformat(), "due_days": 7,
    })
    assert r.status_code == 200, r.text
    return r.json()


def test_board_proration_totals_the_same_month_either_way():
    from datetime import date
    from routes.recurring_charges import board_proration
    before = board_proration(65000, 40000, date(2026, 10, 16), month_invoiced=False)
    after = board_proration(65000, 40000, date(2026, 10, 16), month_invoiced=True)
    assert (before["proration_cents"], before["applies_to"]) == (12097, "this")
    assert (after["proration_cents"], after["applies_to"]) == (-12903, "next")
    # billed at the new level plus the charge == billed at the old level less the credit
    assert 40000 + before["proration_cents"] == 65000 + after["proration_cents"] == 52097
    assert board_proration(65000, 40000, date(2026, 10, 1), month_invoiced=False)["proration_cents"] == 0


def test_a_board_level_must_be_a_monthly_item():
    db = _FakeDB()
    staff, _ = _billing_client(_admin(), db)
    r = staff.post("/api/billing/catalog", json={"description": "Stall board", "unit_amount": 650, "billing_kind": "per_occurrence", "category": "board"})
    assert r.status_code == 422


def test_a_board_move_before_the_month_is_invoiced_swaps_the_line_and_prorates_on_this_invoice(monkeypatch):
    from routes.recurring_charges import board_proration
    db, staff, recurring, stall, pasture, blanket, today, _ = _board_setup(monkeypatch)
    charge = _board_charge(recurring, stall, blanket, today)
    expected = board_proration(65000, 40000, today, month_invoiced=False)

    preview = recurring.post("/api/billing/board-moves/preview", json={"horse_id": "horse-1", "to_catalog_item_id": pasture["id"]})
    assert preview.status_code == 200, preview.text
    assert preview.json()["proration_cents"] == expected["proration_cents"]
    assert db.recurring_charges.rows[0]["items"][0]["catalog_item_id"] == stall["id"]  # preview wrote nothing
    assert db.notifications.rows == []

    move = recurring.post("/api/billing/board-moves", json={"horse_id": "horse-1", "to_catalog_item_id": pasture["id"]})
    assert move.status_code == 200, move.text
    body = move.json()
    assert (body["from"]["description"], body["to"]["description"], body["applies_to"]) == ("Stall board", "Pasture board", "this")
    rc = db.recurring_charges.rows[0]
    assert [li["catalog_item_id"] for li in rc["items"]] == [pasture["id"], blanket["id"]]  # the add-on line is untouched
    horse = db.horses.rows[0]
    assert (horse["board_item_id"], horse["board_level"], horse["board_since"]) == (pasture["id"], "Pasture board", today.isoformat())
    assert [n["event_type"] for n in db.notifications.rows] == ["barn_board.moved"]
    assert "Valencia moved from Stall board to Pasture board" in db.notifications.rows[0]["summary"]
    assert db.board_moves.rows[0]["recurring_charge_id"] == charge["id"]

    run = recurring.post("/api/admin/recurring-charges/run", json={}).json()
    assert run["generated_count"] == 1
    inv = db.invoices.rows[0]
    expected_total = round(400 + 25 + expected["proration_cents"] / 100.0, 2)
    assert inv["total"] == expected_total
    if expected["proration_cents"]:
        assert inv["items"][-1]["description"].startswith("Board change proration: Stall board to Pasture board")
        assert db.recurring_charges.rows[0]["pending_adjustments"] == []
        assert db.recurring_charges.rows[0]["applied_adjustments"][0]["invoice_id"] == inv["id"]


def test_a_board_move_after_the_month_is_invoiced_credits_next_month(monkeypatch):
    from routes.recurring_charges import board_proration, _next_period
    db, staff, recurring, stall, pasture, blanket, today, _ = _board_setup(monkeypatch)
    _board_charge(recurring, stall, blanket, today)
    recurring.post("/api/admin/recurring-charges/run", json={})
    assert db.invoices.rows[0]["total"] == 675.0
    expected = board_proration(65000, 40000, today, month_invoiced=True)
    this_period = f"{today.year:04d}-{today.month:02d}"

    body = recurring.post("/api/billing/board-moves", json={"horse_id": "horse-1", "to_catalog_item_id": pasture["id"]}).json()

    assert (body["applies_to"], body["month_invoiced"], body["proration_cents"]) == ("next", True, expected["proration_cents"])
    assert body["for_period"] == _next_period(this_period)
    assert recurring.post("/api/admin/recurring-charges/run", json={}).json()["generated_count"] == 0  # this month untouched
    nxt = recurring.post("/api/admin/recurring-charges/run", json={"period": _next_period(this_period)}).json()
    assert nxt["generated_count"] == 1
    inv = db.invoices.rows[1]
    assert inv["total"] == round(400 + 25 + expected["proration_cents"] / 100.0, 2)
    assert inv["items"][-1]["amount"] == round(expected["proration_cents"] / 100.0, 2)


def test_a_first_board_assignment_creates_the_monthly_charge(monkeypatch):
    from routes.recurring_charges import board_proration
    db, staff, recurring, stall, pasture, blanket, today, _ = _board_setup(monkeypatch)
    expected = board_proration(0, 65000, today, month_invoiced=False)

    r = recurring.post("/api/billing/board-moves", json={"horse_id": "horse-1", "to_catalog_item_id": stall["id"]})

    assert r.status_code == 200, r.text
    assert r.json()["from"] is None and r.json()["proration_cents"] == expected["proration_cents"]
    rc = db.recurring_charges.rows[0]
    assert (rc["owner_id"], rc["horse_id"], rc["active"], rc["items"][0]["catalog_item_id"]) == ("owner-1", "horse-1", True, stall["id"])
    assert len(rc["pending_adjustments"]) == (1 if expected["proration_cents"] else 0)


def test_board_move_refusals(monkeypatch):
    db, staff, recurring, stall, pasture, blanket, today, timedelta = _board_setup(monkeypatch)
    _board_charge(recurring, stall, blanket, today)
    post = lambda **b: recurring.post("/api/billing/board-moves", json={"horse_id": "horse-1", **b})  # noqa: E731
    assert post(to_catalog_item_id=stall["id"]).status_code == 409                     # already on it
    assert post(to_catalog_item_id=blanket["id"]).status_code == 422                   # not a board level
    assert post(to_catalog_item_id=pasture["id"], effective_date=(today + timedelta(days=1)).isoformat()).status_code == 422
    last_month = (today.replace(day=1) - timedelta(days=1)).isoformat()
    assert post(to_catalog_item_id=pasture["id"], effective_date=last_month).status_code == 422
    assert recurring.post("/api/billing/board-moves", json={"horse_id": "nope", "to_catalog_item_id": pasture["id"]}).status_code == 404
    owner = _recurring_client(_owner(id="owner-1"), db)
    assert owner.post("/api/billing/board-moves/preview", json={"horse_id": "horse-1", "to_catalog_item_id": pasture["id"]}).status_code == 403
    assert db.board_moves.rows == [] and db.recurring_charges.rows[0]["items"][0]["catalog_item_id"] == stall["id"]


# ---------------------------------------------------------------- FD-2026-10-02-41: who may see billing

def test_only_staff_and_payers_can_list_invoices_and_a_minor_account_never_can():
    db = _FakeDB()
    staff, _ = _billing_client(_admin(), db)
    staff.post("/api/invoices", json=_invoice_body(owner_id="parent-1"))
    staff.post("/api/invoices", json=_invoice_body(owner_id="owner-1"))
    staff.post("/api/invoices", json=_invoice_body(owner_id="parent-1", status="draft"))

    for role in ("rider", "groom", "working_student", "veterinarian", "farrier"):
        other, _ = _billing_client(_owner(id=f"{role}-1", role=role), db)
        assert other.get("/api/invoices").status_code == 403, role

    parent, _ = _billing_client(_owner(id="parent-1", role="parent"), db)
    rows = parent.get("/api/invoices").json()
    assert [(r["owner_id"], r["status"]) for r in rows] == [("parent-1", "open")]  # own only, no draft

    trainer, _ = _billing_client(_admin(id="trainer-1", role="trainer"), db)
    assert len(trainer.get("/api/invoices").json()) == 3

    for status in ("minor_13_to_17", "under_13", "unknown"):
        minor, _ = _billing_client(_owner(id="owner-1", minor_status=status), db)
        assert minor.get("/api/invoices").status_code == 403, status
        assert minor.get("/api/invoices/payment-options").status_code == 403
        inv_id = db.invoices.rows[1]["id"]
        assert minor.get(f"/api/invoices/{inv_id}/fee-preview").status_code == 403
        assert minor.post(f"/api/invoices/{inv_id}/viewed").status_code == 403
        assert minor.post(f"/api/invoices/{inv_id}/checkout", json={"payment_rail": "card"}).status_code == 403
    adult, _ = _billing_client(_owner(id="owner-1", minor_status="adult"), db)
    assert adult.get("/api/invoices").status_code == 200


def test_a_parent_can_be_the_payer_of_a_monthly_charge_and_a_minor_cannot():
    db = _FakeDB()
    db.users.rows.extend([
        {"id": "parent-1", "full_name": "Pat Parent", "email": "p@example.test", "role": "parent", "barn_id": "barn-1", "minor_status": "adult"},
        {"id": "kid-1", "full_name": "Kit Kid", "email": "k@example.test", "role": "horse_owner", "barn_id": "barn-1",
         "minor_status": "minor_13_to_17"},
        {"id": "rider-1", "full_name": "Rae Rider", "email": "r@example.test", "role": "rider", "barn_id": "barn-1"},
    ])
    recurring = _recurring_client(_admin(), db)
    today = _dt.now(timezone.utc).date()
    body = lambda owner: {"owner_id": owner, "description": "Lessons", "day_of_month": 1,  # noqa: E731
                          "items": [{"description": "Weekly lesson", "quantity": 4, "unit_amount": 60}],
                          "start_date": today.replace(day=1).isoformat(), "due_days": 7}

    assert recurring.post("/api/recurring-charges", json=body("parent-1")).status_code == 200
    assert recurring.post("/api/recurring-charges", json=body("kid-1")).status_code == 404
    assert recurring.post("/api/recurring-charges", json=body("rider-1")).status_code == 404
    assert [rc["owner_id"] for rc in db.recurring_charges.rows] == ["parent-1"]
# ---------------------------------------------------------------- FD-2026-10-02-41: automatic monthly invoices, per barn

def test_automatic_generation_is_off_by_default_and_only_managers_turn_it_on():
    db = _FakeDB()
    db.barns.rows.append({'id': _admin().get('barn_id') or 'primary'})
    recurring = _recurring_client(_admin(), db)
    assert recurring.get("/api/billing/settings").json()["auto_generate_monthly"] is False
    owner = _recurring_client(_owner(id="owner-1"), db)
    assert owner.put("/api/billing/settings", json={"auto_generate_monthly": True}).status_code == 403
    on = recurring.put("/api/billing/settings", json={"auto_generate_monthly": True})
    assert on.status_code == 200 and on.json()["auto_generate_monthly"] is True
    assert db.barns.rows[0]["billing_settings"]["auto_generate_monthly"] is True


def test_the_daily_pass_generates_only_for_opted_in_barns_and_only_charges_due_by_today(monkeypatch):
    import asyncio
    from datetime import date
    import routes.recurring_charges as rc_module
    import routes.billing as billing_module
    async def fake_send(*a, **k):
        return {"ok": True}
    monkeypatch.setattr(billing_module, "mailer_send", fake_send)
    db = _FakeDB()
    db.users.rows.append({"id": "owner-1", "full_name": "Rian Ray", "email": "o@example.test", "role": "horse_owner", "barn_id": "barn-1", "minor_status": "adult"})
    db.barns.rows.append({"id": "barn-1", "name": "Pilot Stable"})
    recurring = _recurring_client(_admin(), db)
    today = _dt.now(timezone.utc).date()
    tenth = date(today.year, today.month, 10)
    for day, name in ((5, "Board"), (20, "Late add-on")):
        r = recurring.post("/api/recurring-charges", json={
            "owner_id": "owner-1", "description": name, "day_of_month": day, "due_days": 7,
            "items": [{"description": name, "quantity": 1, "unit_amount": 100}],
            "start_date": date(today.year, today.month, 1).isoformat()})
        assert r.status_code == 200, r.text

    off = asyncio.run(rc_module.run_daily_recurring_automation(db, today=tenth))
    assert (off["barns"], off["generated"], len(db.invoices.rows)) == (0, 0, 0)  # not opted in

    recurring.put("/api/billing/settings", json={"auto_generate_monthly": True})
    first = asyncio.run(rc_module.run_daily_recurring_automation(db, today=tenth))
    assert (first["barns"], first["generated"]) == (1, 1)
    inv = db.invoices.rows[0]
    assert (inv["notes"], inv["invoice_number"], bool(inv["sent_at"])) == ("Board", "INV-0001", True)
    assert db.barns.rows[0]["billing_settings"]["last_auto_run"]["generated_count"] == 1
    assert [n["event_type"] for n in db.notifications.rows] == ["barn_invoice.sent"]

    again = asyncio.run(rc_module.run_daily_recurring_automation(db, today=tenth))
    assert (again["generated"], len(db.invoices.rows)) == (0, 1)  # same day, nothing new
    later = asyncio.run(rc_module.run_daily_recurring_automation(db, today=date(today.year, today.month, 20)))
    assert (later["generated"], len(db.invoices.rows)) == (1, 2)  # the day-20 charge on its day



def test_pending_processor_refund_never_records_returned_funds(monkeypatch):
    from types import SimpleNamespace
    calls=[]
    def create(params,options):
        calls.append(params)
        return {'id':'re_pending','status':'pending','currency':'usd','amount':params['amount'],'payment_intent':params.get('payment_intent')}
    monkeypatch.setattr('routes.billing.stripe_client',lambda:SimpleNamespace(v1=SimpleNamespace(refunds=SimpleNamespace(create=create))))
    db=_FakeDB();db.invoices.rows.append(_invoice(status='paid',stripe_payment_intent_id='pi_exact'))
    client,_=_billing_client(_admin(),db)
    response=client.post('/api/invoices/inv-1/stripe-refund',json={'amount':40})
    assert response.status_code==409
    assert db.invoices.rows[0]['status']=='paid' and not db.invoices.rows[0].get('refunded_amount')
    assert db.invoices.rows[0]['financial_command']
    assert client.post('/api/invoices/inv-1/stripe-refund',json={'amount':40}).status_code==409
    assert len(calls)==1


def test_fake_matcher_keeps_first_view_predicates_conjunctive():
    query = {"status": {"$ne": "draft"}, "viewed_at": {"$in": [None, ""]}}
    assert _matches({"status": "open"}, query)
    assert _matches({"status": "paid", "viewed_at": None}, query)
    assert _matches({"viewed_at": ""}, query)  # Mongo $ne includes an absent scalar field.
    assert not _matches({"status": "draft"}, query)
    assert not _matches({"status": "open", "viewed_at": "2026-10-16T18:00:00+00:00"}, query)
    assert not _matches({"status": None}, {"status": {"$ne": None}})
    assert not _matches({}, {"status": {"$ne": None}})


def test_fake_invoice_message_projection_honors_explicit_id():
    import asyncio

    async def verify():
        messages = _FakeDB().invoice_email_messages
        message = {"_id": "test-projection-message", "dispatch_id": "test-projection-dispatch", "extra": "omit"}
        scope = {"_id": {"$in": [message["_id"]]}}
        await messages.insert_one(message)
        assert await messages.find_one(scope) == message
        assert await messages.find_one({"_id": "test-unmatched-message"}) is None
        assert await messages.find(scope, {"_id": 0, "dispatch_id": 1}).to_list(length=1) == [
            {"dispatch_id": message["dispatch_id"]}
        ]
        # The shared fake historically omits implicit identity on field inclusion.
        assert await messages.find_one(scope, {"dispatch_id": 1}) == {"dispatch_id": message["dispatch_id"]}

        [projected] = await messages.find(scope, {"_id": 1, "dispatch_id": 1}).to_list(length=1)
        assert projected == {"_id": message["_id"], "dispatch_id": message["dispatch_id"]}

    asyncio.run(verify())

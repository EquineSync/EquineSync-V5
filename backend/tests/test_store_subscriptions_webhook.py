"""FD-2026-09-11-03 slice 2 — the RevenueCat webhook receiver.

Real router on a FastAPI test client (the fake transport), fake DB, no
RevenueCat and no Stripe. Pins: the authorization model, idempotency by event
id, the event-to-state mapping for the whole lifecycle, out-of-order delivery,
the one-active-source backstop, the retry answer for an unknown user, the
transfer, and that no raw store transaction identifier lands anywhere.
"""
from __future__ import annotations

import sys
from pathlib import Path
from typing import Any, Dict, List

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pymongo.errors import DuplicateKeyError

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from core import store_subscription_events as ev  # noqa: E402
from core import store_subscriptions as ss  # noqa: E402
from core.entitlements import plan_by_code  # noqa: E402
from routes import store_subscriptions_webhook as wh  # noqa: E402

SECRET = "rc_webhook_local_test_value"
RAW_TRANSACTION = "2000000987654321"
RAW_ORIGINAL = "2000000123456789"
USER = {"id": "u-mgr", "role": "barn_manager", "barn_id": "barn-1", "email": "m@x.test"}
OWNER = {"id": "u-owner", "role": "horse_owner", "barn_id": None, "email": "o@x.test"}
PRODUCT = "com.equinesync.app.starter_barn.monthly"
PRODUCT_UP = "com.equinesync.app.advanced_barn.monthly"
OWNER_PRODUCT = "com.equinesync.app.individual_owner.annual"
T0 = 1_780_000_000_000  # epoch ms


# ---------------------------------------------------------------------------
# Fake DB
# ---------------------------------------------------------------------------

def _matches(doc: Dict[str, Any], query: Dict[str, Any]) -> bool:
    return all(doc.get(k) == v for k, v in (query or {}).items())


class _Coll:
    def __init__(self, rows=None, unique=None):
        self.rows: List[Dict[str, Any]] = list(rows or [])
        self.unique = unique

    async def find_one(self, query, projection=None):
        for row in self.rows:
            if _matches(row, query):
                return {k: v for k, v in row.items() if k != "_id"}
        return None

    async def create_index(self, *args, **kwargs):
        return None

    async def insert_one(self, doc):
        if self.unique and any(r.get(self.unique) == doc.get(self.unique) for r in self.rows):
            raise DuplicateKeyError(f"dup {self.unique}")
        self.rows.append(dict(doc))

    async def update_one(self, query, update, upsert=False):
        for row in self.rows:
            if _matches(row, query):
                row.update(update.get("$set", {}))
                for k, v in update.get("$inc", {}).items():
                    row[k] = row.get(k, 0) + v
                return
        if upsert:
            doc = dict(query)
            doc.update(update.get("$setOnInsert", {}))
            doc.update(update.get("$set", {}))
            self.rows.append(doc)


class _DB:
    def __init__(self):
        self._colls: Dict[str, _Coll] = {"store_billing_events": _Coll(unique="event_id")}

    def __getattr__(self, name):
        if name.startswith("_"):
            raise AttributeError(name)
        return self._colls.setdefault(name, _Coll())

    def all_rows(self):
        return [row for coll in self._colls.values() for row in coll.rows]


def _client(db: _DB) -> TestClient:
    app = FastAPI()
    app.include_router(wh.build_router(db=db), prefix="/api")
    return TestClient(app)


def _seed(db: _DB, *users):
    for user in users:
        db.users.rows.append(dict(user))
    db.barns.rows.append({"id": "barn-1", "name": "Barn", "subscription_id": None})


def _event(kind: str, *, event_id: str, at: int, user: str = "u-mgr", product: str = PRODUCT, **extra):
    body = {
        "id": event_id, "type": kind, "app_user_id": user, "aliases": [user],
        "store": "PLAY_STORE", "environment": "SANDBOX", "product_id": product,
        "period_type": "NORMAL", "event_timestamp_ms": at, "purchased_at_ms": at,
        "expiration_ms": at + 30 * 86_400_000, "transaction_id": RAW_TRANSACTION,
        "original_transaction_id": RAW_ORIGINAL, "price": 79.99, "currency": "USD",
        "entitlement_ids": ["starter_barn"],
    }
    body.update(extra)
    return {"api_version": "1.0", "event": body}


def _post(client: TestClient, body, auth: str | None = SECRET):
    headers = {"Authorization": auth} if auth is not None else {}
    return client.post("/api/webhook/store-subscriptions", json=body, headers=headers)


@pytest.fixture
def secret(monkeypatch):
    monkeypatch.delenv("REVENUECAT_WEBHOOK_ENABLED", raising=False)
    monkeypatch.setenv("REVENUECAT_WEBHOOK_SECRET", SECRET)
    monkeypatch.setenv("APP_ENV", "test")


# ---------------------------------------------------------------------------
# Authorization
# ---------------------------------------------------------------------------

def test_webhook_public_exports_resolve_and_build_router():
    assert all(hasattr(wh, name) for name in wh.__all__)
    assert wh.SECRET_ENV == "REVENUECAT_WEBHOOK_SECRET"
    assert any(route.path == wh.WEBHOOK_PATH for route in wh.build_router(db=_DB()).routes)


@pytest.mark.parametrize("enabled", [None, "true"], ids=["secret-only", "explicitly-enabled"])
def test_the_authorization_header_is_compared_with_the_configured_secret(secret, monkeypatch, enabled):
    if enabled:
        monkeypatch.setenv("REVENUECAT_WEBHOOK_ENABLED", enabled)
    client = _client(_DB())
    body = _event("TEST", event_id="e-auth", at=T0)
    assert _post(client, body, auth="wrong").status_code == 401
    assert _post(client, body, auth=SECRET).status_code == 200
    assert _post(client, body, auth=f"Bearer {SECRET}").status_code == 200
    assert wh.verify_authorization(SECRET, f"Bearer {SECRET}") is True
    assert _post(client, {"api_version": "1.0", "not_an_event": {}}).status_code == 400


@pytest.mark.parametrize("app_env", [None, "development", "test", "staging", "prod", "production"])
@pytest.mark.parametrize(("enabled", "configured", "header", "status"), [
    (None, None, None, 503),
    ("true", None, SECRET, 503),
    ("true", "   ", None, 503),
    ("true", "Bearer  ", "Bearer", 503),
    ("false", SECRET, SECRET, 503),
    ("unknown", SECRET, SECRET, 503),
    ("true", SECRET, None, 401),
    ("true", SECRET, "wrong", 401),
    ("true", SECRET, "Bearer ", 401),
], ids=["unused", "missing-secret", "blank-secret", "empty-bearer-secret", "disabled",
        "invalid-switch", "missing-header", "wrong-header", "empty-bearer-header"])
def test_webhook_denial_precedes_body_read_and_ledger_access(monkeypatch, app_env, enabled, configured, header, status):
    for key, value in (("APP_ENV", app_env), ("REVENUECAT_WEBHOOK_ENABLED", enabled),
                       ("REVENUECAT_WEBHOOK_SECRET", configured)):
        if value is None:
            monkeypatch.delenv(key, raising=False)
        else:
            monkeypatch.setenv(key, value)

    async def unexpected_body_read(request):
        pytest.fail("Denied webhook read the body")

    monkeypatch.setattr(wh.Request, "body", unexpected_body_read)
    db = _DB()
    r = _post(_client(db), {}, auth=header)
    assert r.status_code == status
    assert db.all_rows() == []


def test_active_sentry_cannot_read_a_denied_webhook_body(secret, monkeypatch):
    import sentry_sdk
    from sentry_sdk.transport import Transport
    from core import monitoring

    class Capture(Transport):
        def __init__(self):
            super().__init__()
            self.item_types = []

        def capture_envelope(self, envelope):
            self.item_types.extend(item.headers.get("type") for item in envelope.items)

    capture = Capture()
    real_init = sentry_sdk.init
    previous_client = sentry_sdk.get_global_scope().client
    monkeypatch.setattr(sentry_sdk, "init", lambda **kw: real_init(**kw, transport=capture))
    monkeypatch.setenv("SENTRY_DSN", "https://public@o0.ingest.invalid/1")
    monkeypatch.setenv("SENTRY_TRACES_SAMPLE_RATE", "1.0")
    try:
        assert monitoring.init_sentry()  # Like server startup, enable instrumentation before building routes.
        db = _DB()
        app = FastAPI()
        app.include_router(wh.build_router(db=db), prefix="/api")
        reads = []

        async def observed_app(scope, receive, send):
            async def observed_receive():
                message = await receive()
                if message["type"] == "http.request":
                    reads.append(message["type"])
                return message
            await app(scope, observed_receive, send)

        with TestClient(observed_app) as client:
            assert _post(client, {}, auth=None).status_code == 401
            assert not reads, "Sentry-enabled denial consumed the JSON body"
            assert db.all_rows() == []
            assert _post(client, _event("TEST", event_id="e-sentry", at=T0)).status_code == 200
            assert reads and db.store_billing_events.rows[0]["processing_status"] == "ok"
        sentry_sdk.flush()
        assert "transaction" in capture.item_types
    finally:
        sentry_sdk.get_client().close()
        sentry_sdk.get_global_scope().set_client(previous_client)


@pytest.mark.parametrize("value", ["", " ", "Bearer", "bEaReR  ", "Bearer\t "])
def test_empty_credentials_never_authenticate(value):
    assert wh.verify_authorization(value, value) is False


# A header a sender could really present: close to the configured value, so a log that echoed either would show it.
MISTYPED = SECRET + "-mistyped"
BODY_MARKER = "synthetic-webhook-body-marker"


@pytest.mark.parametrize(("enabled", "configured", "header", "status", "reason"), [
    (None, None, MISTYPED, 503, "receiver_not_enabled"),
    ("false", SECRET, SECRET, 503, "receiver_not_enabled"),
    ("true", SECRET, None, 401, "no_credential"),
    (None, SECRET, "Bearer ", 401, "no_credential"),
    ("true", SECRET, MISTYPED, 401, "credential_mismatch"),
    (None, SECRET, f"Bearer {MISTYPED}", 401, "credential_mismatch"),
], ids=["unused", "switched-off", "no-header", "scheme-only-header", "mistyped-header", "mistyped-bearer-header"])
def test_each_refusal_writes_one_log_line_that_names_it_and_nothing_secret(monkeypatch, caplog, enabled, configured,
                                                                          header, status, reason):
    """Every case is a configuration the service starts with and a request a sender can make."""
    import logging

    for key, value in (("REVENUECAT_WEBHOOK_ENABLED", enabled), ("REVENUECAT_WEBHOOK_SECRET", configured)):
        if value is None:
            monkeypatch.delenv(key, raising=False)
        else:
            monkeypatch.setenv(key, value)
    body = _event("TEST", event_id="e-refused", at=T0, note=BODY_MARKER)
    with caplog.at_level(logging.DEBUG):
        response = _post(_client(_DB()), body, auth=header)
    assert response.status_code == status
    lines = [record.getMessage() for record in caplog.records if record.name == wh.logger.name]
    assert lines == [f"store-subscriptions webhook refused: status={status} reason={reason}"]
    for value in (MISTYPED, SECRET, BODY_MARKER):   # the header, the configured value, the body: in no logger's line
        assert value not in caplog.text


# ---------------------------------------------------------------------------
# Purchase, idempotency, and what never lands
# ---------------------------------------------------------------------------

def test_an_initial_purchase_creates_the_store_row_points_the_barn_and_projects_the_account(secret):
    db = _DB()
    _seed(db, USER)
    client = _client(db)
    r = _post(client, _event("INITIAL_PURCHASE", event_id="e-1", at=T0))
    assert r.status_code == 200, r.text
    assert r.json() == {"received": True, "handled": True, "type": "INITIAL_PURCHASE", "status": "ok", "idempotent": False}

    row = db.subscriptions.rows[0]
    assert row["id"] == "store_barn-1"
    assert row["barn_id"] == "barn-1" and row["owner_user_id"] == "u-mgr"
    assert row["billing_provider"] == "google" and row["purchase_platform"] == "android"
    assert row["store"] == "play" and row["store_environment"] == "sandbox"
    assert row["plan_tier_code"] == "starter_barn" and row["billing_cycle"] == "monthly"
    assert row["amount_cents"] == plan_by_code("starter_barn")["monthly_price_cents"]
    assert row["status"] == "active" and row["cancel_at_period_end"] is False
    assert row["current_period_start"] < row["current_period_end"]
    assert row["store_transaction_hash"] == ss.transaction_hash(RAW_ORIGINAL)
    assert row["store_last_event_at_ms"] == T0 and row["source_conflict"] is None
    assert row["stripe_subscription_id"] is None and row["stripe_customer_id"] is None
    assert row["entitlements_snapshot"] == plan_by_code("starter_barn")["feature_limits"]

    barn = db.barns.rows[0]
    assert barn["subscription_id"] == "store_barn-1"
    assert barn["subscription_entitlements"] == row["entitlements_snapshot"]

    projected = db.account_subscriptions.rows[0]
    assert projected["account_id"] == "barn-1" and projected["billing_provider"] == "google"
    assert projected["purchase_platform"] == "android" and projected["plan_code"] == "starter_barn"
    assert db.account_usage_limits.rows[0]["account_id"] == "barn-1"

    claim = db.store_billing_events.rows[0]
    assert claim["event_id"] == "e-1" and claim["processing_status"] == "ok"
    assert claim["account_id"] == "barn-1" and claim["retry_count"] == 0
    assert "initial_purchase" in claim["summary"]

    entry = db.audit_log.rows[0]
    assert entry["action"] == "store_subscription.initial_purchase"
    assert entry["barn_id"] == "barn-1" and entry["resource_id"] == "store_barn-1"
    assert entry["metadata"]["product_id"] == PRODUCT and entry["metadata"]["status"] == "active"

    # FD-2026-09-11-04: no raw store transaction identifier anywhere.
    flat = repr(db.all_rows()) + r.text
    assert RAW_TRANSACTION not in flat and RAW_ORIGINAL not in flat


def test_a_six_month_app_store_purchase_maps_from_the_product_id_suffix(secret):
    """FD-2026-09-14-01: the six-month period the stores sell where Apple's
    ceiling blocks annual. The receiver reads the product id, never the
    RevenueCat package identifier, so ``$rc_six_month`` needs no change here;
    the row carries the cycle and the parity amount, and the store's own
    charged price (D-13 variances) is not what the row records."""
    db = _DB()
    _seed(db, USER)
    client = _client(db)
    r = _post(client, _event("INITIAL_PURCHASE", event_id="e-6m", at=T0, store="APP_STORE",
                             product="com.equinesync.app.advanced_barn.six_month", price=749.99,
                             expiration_ms=T0 + 182 * 86_400_000, entitlement_ids=["advanced_barn"]))
    assert r.status_code == 200, r.text
    assert r.json()["handled"] is True
    row = db.subscriptions.rows[0]
    assert row["billing_provider"] == "apple" and row["purchase_platform"] == "ios"
    assert row["plan_tier_code"] == "advanced_barn" and row["billing_cycle"] == "six_month"
    assert row["amount_cents"] == plan_by_code("advanced_barn")["six_month_price_cents"] == 74999
    assert row["store_product_id"] == "com.equinesync.app.advanced_barn.six_month"
    assert row["entitlements_snapshot"] == plan_by_code("advanced_barn")["feature_limits"]


def test_the_same_event_id_is_processed_once(secret):
    db = _DB()
    _seed(db, USER)
    client = _client(db)
    body = _event("INITIAL_PURCHASE", event_id="e-1", at=T0)
    assert _post(client, body).status_code == 200
    r = _post(client, body)
    assert r.status_code == 200
    assert r.json() == {"received": True, "handled": True, "idempotent": True, "status": "ok"}
    assert len(db.subscriptions.rows) == 1
    assert len(db.audit_log.rows) == 1
    assert len(db.store_billing_events.rows) == 1


# ---------------------------------------------------------------------------
# Lifecycle mapping
# ---------------------------------------------------------------------------

def _status(db: _DB):
    row = db.subscriptions.rows[0]
    return row["status"], row["cancel_at_period_end"], db.barns.rows[0].get("subscription_id")


def test_the_lifecycle_maps_onto_the_states_the_stripe_webhook_produces(secret):
    db = _DB()
    _seed(db, USER)
    client = _client(db)
    day = 86_400_000

    assert _post(client, _event("INITIAL_PURCHASE", event_id="e-1", at=T0, period_type="TRIAL")).status_code == 200
    assert _status(db) == ("trialing", False, "store_barn-1")

    assert _post(client, _event("RENEWAL", event_id="e-2", at=T0 + 7 * day)).status_code == 200
    assert _status(db) == ("active", False, "store_barn-1")

    # Auto-renew off: access until the period ends, the barn still points here.
    assert _post(client, _event("CANCELLATION", event_id="e-3", at=T0 + 8 * day, cancel_reason="UNSUBSCRIBE")).status_code == 200
    assert _status(db) == ("active", True, "store_barn-1")

    assert _post(client, _event("UNCANCELLATION", event_id="e-4", at=T0 + 9 * day)).status_code == 200
    assert _status(db) == ("active", False, "store_barn-1")

    # Grace period: past_due keeps the entitlement, as it does for Stripe.
    assert _post(client, _event("BILLING_ISSUE", event_id="e-5", at=T0 + 37 * day)).status_code == 200
    assert _status(db) == ("past_due", False, "store_barn-1")

    assert _post(client, _event("RENEWAL", event_id="e-6", at=T0 + 40 * day)).status_code == 200
    assert _status(db) == ("active", False, "store_barn-1")

    assert _post(client, _event("SUBSCRIPTION_PAUSED", event_id="e-7", at=T0 + 70 * day)).status_code == 200
    status, _flag, pointer = _status(db)
    assert status == "paused" and pointer is None
    assert db.barns.rows[0]["subscription_entitlements"] == plan_by_code("free")["feature_limits"]
    assert db.barns.rows[0]["last_inactive_subscription_id"] == "store_barn-1"

    assert _post(client, _event("RENEWAL", event_id="e-8", at=T0 + 80 * day)).status_code == 200
    assert _status(db) == ("active", False, "store_barn-1")

    assert _post(client, _event("EXPIRATION", event_id="e-9", at=T0 + 110 * day, expiration_reason="UNSUBSCRIBE")).status_code == 200
    status, _flag, pointer = _status(db)
    assert status == "canceled" and pointer is None
    assert db.subscriptions.rows[0]["canceled_at"]
    assert db.account_subscriptions.rows[0]["subscription_status"] == "canceled"
    assert db.account_usage_limits.rows[0]["plan_code"] == "free"

    labels = [e["action"] for e in db.audit_log.rows]
    assert labels == ["store_subscription." + k for k in (
        "initial_purchase", "renewal", "cancellation", "uncancellation", "billing_issue",
        "renewal", "subscription_paused", "renewal", "expiration")]


def test_a_refund_revokes_access_now_and_a_billing_error_cancellation_is_past_due(secret):
    db = _DB()
    _seed(db, USER)
    client = _client(db)
    assert _post(client, _event("INITIAL_PURCHASE", event_id="e-1", at=T0)).status_code == 200
    assert _post(client, _event("CANCELLATION", event_id="e-2", at=T0 + 1, cancel_reason="BILLING_ERROR")).status_code == 200
    assert _status(db) == ("past_due", True, "store_barn-1")
    assert _post(client, _event("CANCELLATION", event_id="e-3", at=T0 + 2, cancel_reason="CUSTOMER_SUPPORT")).status_code == 200
    assert _status(db) == ("canceled", True, None)
    assert db.subscriptions.rows[0]["canceled_at"]


def test_a_product_change_is_pending_until_the_renewal_that_carries_it(secret):
    db = _DB()
    _seed(db, USER)
    client = _client(db)
    assert _post(client, _event("INITIAL_PURCHASE", event_id="e-1", at=T0)).status_code == 200
    r = _post(client, _event("PRODUCT_CHANGE", event_id="e-2", at=T0 + 1, new_product_id=PRODUCT_UP))
    assert r.status_code == 200
    row = db.subscriptions.rows[0]
    assert row["plan_tier_code"] == "starter_barn" and row["store_product_id"] == PRODUCT
    assert row["pending_store_product_id"] == PRODUCT_UP
    assert db.account_subscriptions.rows[0]["plan_code"] == "starter_barn"

    assert _post(client, _event("RENEWAL", event_id="e-3", at=T0 + 2, product=PRODUCT_UP)).status_code == 200
    row = db.subscriptions.rows[0]
    assert row["plan_tier_code"] == "advanced_barn" and row["store_product_id"] == PRODUCT_UP
    assert row["pending_store_product_id"] is None
    assert row["amount_cents"] == plan_by_code("advanced_barn")["monthly_price_cents"]
    assert row["entitlements_snapshot"] == plan_by_code("advanced_barn")["feature_limits"]
    assert db.barns.rows[0]["subscription_entitlements"] == plan_by_code("advanced_barn")["feature_limits"]
    assert db.account_subscriptions.rows[0]["plan_code"] == "advanced_barn"


def test_an_older_event_delivered_late_changes_nothing(secret):
    db = _DB()
    _seed(db, USER)
    client = _client(db)
    assert _post(client, _event("INITIAL_PURCHASE", event_id="e-1", at=T0)).status_code == 200
    assert _post(client, _event("EXPIRATION", event_id="e-3", at=T0 + 100)).status_code == 200
    assert _status(db)[0] == "canceled"
    r = _post(client, _event("RENEWAL", event_id="e-2", at=T0 + 50))
    assert r.status_code == 200
    assert r.json()["status"] == "stale" and r.json()["handled"] is False
    assert _status(db)[0] == "canceled"
    assert [e["processing_status"] for e in db.store_billing_events.rows] == ["ok", "ok", "stale"]
    assert len(db.audit_log.rows) == 2


# ---------------------------------------------------------------------------
# One active subscription per account from one source
# ---------------------------------------------------------------------------

def test_a_store_purchase_over_an_active_stripe_subscription_is_recorded_as_a_source_conflict(secret):
    db = _DB()
    _seed(db, USER)
    db.subscriptions.rows.append({
        "id": "sub_stripe_1", "barn_id": "barn-1", "plan_tier_code": "starter_barn", "status": "active",
        "stripe_subscription_id": "sub_stripe_1", "stripe_customer_id": "cus_1", "billing_provider": "stripe",
        "entitlements_snapshot": plan_by_code("starter_barn")["feature_limits"],
    })
    db.barns.rows[0]["subscription_id"] = "sub_stripe_1"
    client = _client(db)
    r = _post(client, _event("INITIAL_PURCHASE", event_id="e-1", at=T0))
    assert r.status_code == 200 and r.json()["status"] == "ok"

    store_row = next(r_ for r_ in db.subscriptions.rows if r_["id"] == "store_barn-1")
    assert store_row["status"] == "active"
    assert store_row["source_conflict"]["code"] == "subscription_source_conflict"
    assert store_row["source_conflict"]["active_provider"] == "stripe"
    assert store_row["source_conflict"]["requested_provider"] == "google"
    assert db.barns.rows[0]["subscription_id"] == "sub_stripe_1"
    assert db.account_subscriptions.rows == []
    entry = db.audit_log.rows[0]
    assert entry["action"] == wh.AUDIT_SOURCE_CONFLICT and entry["outcome"] == "failure"
    assert entry["metadata"]["active_provider"] == "stripe"
    assert "source_conflict:stripe" in db.store_billing_events.rows[0]["summary"]


# ---------------------------------------------------------------------------
# Resolution: unknown users retry, aliases resolve, owners bill their own account
# ---------------------------------------------------------------------------

def test_an_unknown_user_answers_503_and_the_replay_succeeds_once_the_user_exists(secret):
    db = _DB()
    db.barns.rows.append({"id": "barn-1", "name": "Barn", "subscription_id": None})
    client = _client(db)
    body = _event("INITIAL_PURCHASE", event_id="e-1", at=T0)
    r = _post(client, body)
    assert r.status_code == 503
    claim = db.store_billing_events.rows[0]
    assert claim["processing_status"] == "account_unresolved" and claim["retry_count"] == 0
    assert db.subscriptions.rows == []

    db.users.rows.append(dict(USER))
    r = _post(client, body)
    assert r.status_code == 200 and r.json()["idempotent"] is False
    claim = db.store_billing_events.rows[0]
    assert claim["processing_status"] == "ok" and claim["retry_count"] == 1
    assert len(db.subscriptions.rows) == 1


def test_an_anonymous_app_user_id_resolves_through_its_alias_and_an_owner_bills_their_own_account(secret):
    db = _DB()
    _seed(db, USER, OWNER)
    client = _client(db)
    body = _event("INITIAL_PURCHASE", event_id="e-1", at=T0, user="$RCAnonymousID:abc",
                  product=OWNER_PRODUCT, store="APP_STORE", aliases=["$RCAnonymousID:abc", "u-owner"])
    r = _post(client, body)
    assert r.status_code == 200, r.text
    row = db.subscriptions.rows[0]
    assert row["owner_user_id"] == "u-owner"
    assert row["barn_id"].startswith("acct_owner_") and row["id"] == f"store_{row['barn_id']}"
    assert row["billing_provider"] == "apple" and row["purchase_platform"] == "ios"
    assert row["plan_tier_code"] == "individual_owner" and row["billing_cycle"] == "annual"
    owner_barn = next(b for b in db.barns.rows if b["id"] == row["barn_id"])
    assert owner_barn["subscription_id"] == row["id"]


# ---------------------------------------------------------------------------
# Test, ignored, unsold stores, unknown products, transfer
# ---------------------------------------------------------------------------

def test_test_events_are_acknowledged_and_ignored_kinds_change_nothing(secret):
    db = _DB()
    _seed(db, USER)
    client = _client(db)
    assert _post(client, _event("TEST", event_id="e-t", at=T0)).json()["handled"] is True
    for kind in ev.IGNORED_EVENTS + ("SOMETHING_NEW",):
        r = _post(client, _event(kind, event_id=f"e-{kind}", at=T0))
        assert r.status_code == 200 and r.json()["status"] == "ignored"
    r = _post(client, _event("INITIAL_PURCHASE", event_id="e-promo", at=T0, store="PROMOTIONAL"))
    assert r.json()["reason"] == "store_not_sold"
    r = _post(client, _event("INITIAL_PURCHASE", event_id="e-prod", at=T0, product="com.other.app.thing.monthly"))
    assert r.json()["reason"] == "unknown_product"
    r = _post(client, _event("INITIAL_PURCHASE", event_id="e-ent", at=T0, product="com.equinesync.app.enterprise.monthly"))
    assert r.json()["reason"] == "unknown_product"
    assert db.subscriptions.rows == [] and db.audit_log.rows == []
    assert all(e["processing_status"] in ("ok", "ignored") for e in db.store_billing_events.rows)


def test_a_transfer_cancels_the_sending_accounts_store_row(secret):
    db = _DB()
    _seed(db, USER, {"id": "u-other", "role": "barn_manager", "barn_id": "barn-2", "email": "x@x.test"})
    db.barns.rows.append({"id": "barn-2", "name": "Other", "subscription_id": None})
    client = _client(db)
    assert _post(client, _event("INITIAL_PURCHASE", event_id="e-1", at=T0)).status_code == 200
    r = _post(client, _event("TRANSFER", event_id="e-2", at=T0 + 1, user="u-other", product=None,
                             transferred_from=["u-mgr"], transferred_to=["u-other"]))
    assert r.status_code == 200 and r.json()["handled"] is True
    assert _status(db) == ("canceled", True, None)
    assert db.audit_log.rows[-1]["action"] == "store_subscription.transfer"
    assert db.store_billing_events.rows[-1]["account_id"] == "barn-1"


# ---------------------------------------------------------------------------
# The pure mapping and the claim race
# ---------------------------------------------------------------------------

def test_the_event_vocabulary_and_the_pure_state_mapping():
    assert set(ev.STATE_EVENTS) <= set(ev.HANDLED_EVENTS)
    assert not set(ev.IGNORED_EVENTS) & set(ev.HANDLED_EVENTS)
    assert ev.REVENUECAT_STORES == {"APP_STORE": "app_store", "MAC_APP_STORE": "app_store", "PLAY_STORE": "play"}
    parsed = ev.parse_revenuecat_webhook(_event("EXPIRATION", event_id="e", at=T0, expiration_reason="billing_error"))
    assert parsed.store == "play" and parsed.environment == "sandbox" and parsed.expiration_reason == "BILLING_ERROR"
    assert parsed.candidate_user_ids == ("u-mgr",)
    state = ev.subscription_state_for(parsed)
    assert (state.status, state.cancel_at_period_end, state.canceled_now, state.label) == (
        "canceled", True, True, "expiration_billing_error")
    with pytest.raises(ValueError):
        ev.subscription_state_for(ev.parse_revenuecat_webhook(_event("TEST", event_id="e", at=T0)))
    with pytest.raises(ValueError):
        ev.parse_revenuecat_webhook({"api_version": "1.0", "event": {"type": "RENEWAL"}})


def test_a_claim_race_resolves_to_the_idempotent_answer_and_an_in_flight_claim_answers_409(secret):
    db = _DB()
    _seed(db, USER)
    db.store_billing_events.rows.append({
        "event_id": "e-1", "processing_status": "processing", "processed_at": wh._now_iso(), "retry_count": 0})
    client = _client(db)
    r = _post(client, _event("RENEWAL", event_id="e-1", at=T0))
    assert r.status_code == 409 and r.json()["in_flight"] is True
    db.store_billing_events.rows[0]["processed_at"] = "2020-01-01T00:00:00+00:00"
    r = _post(client, _event("INITIAL_PURCHASE", event_id="e-1", at=T0))
    assert r.status_code == 200 and r.json()["idempotent"] is False
    assert db.store_billing_events.rows[0]["retry_count"] == 1
    assert len(db.subscriptions.rows) == 1

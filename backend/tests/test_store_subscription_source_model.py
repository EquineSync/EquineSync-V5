"""FD-2026-09-11-03 slice 1 — the entitlement source model for store subscriptions.

Every priced tier has one store product per cycle, identical on both stores,
at web parity; contract-only and free tiers have none. A store purchase
produces a provider-neutral subscription row that carries no raw transaction
id. One account holds one active subscription from one source: a Stripe
checkout for an account with an active store subscription answers 409, as
does the Stripe portal for a store-sourced row, and a store purchase for an
account with an active Stripe subscription is a conflict too. Real router,
fake DB; no Stripe call is reached because the guard runs first.
"""
from __future__ import annotations

import sys
from pathlib import Path
from typing import Any, Dict, List

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from core import store_subscriptions as ss  # noqa: E402
from core.billing_channels import normalize_billing_channel  # noqa: E402
from core.billing_provisioning import PLAN_CATALOG  # noqa: E402
from core.entitlements import (  # noqa: E402
    PAYMENT_PROVIDERS,
    PURCHASE_PLATFORMS,
    plan_by_code,
    plan_to_subscription_plan_shape,
    subscription_to_account_limits_shape,
)
from core.subscription_records import account_subscription_shape  # noqa: E402
from routes.subscriptions import build_router  # noqa: E402

PRICED = [p["tier_code"] for p in PLAN_CATALOG if p.get("stripe_provisioned") and not p.get("contact_sales")]
RAW_TRANSACTION = "2000000123456789"


# ---------------------------------------------------------------------------
# Vocabulary and the product catalogue
# ---------------------------------------------------------------------------

def test_the_two_stores_map_onto_the_provider_and_platform_vocabulary():
    assert ss.STORES == ("app_store", "play")
    assert ss.STORE_PROVIDER == {"app_store": "apple", "play": "google"}
    assert ss.STORE_PLATFORM == {"app_store": "ios", "play": "android"}
    assert set(ss.STORE_PROVIDERS) <= set(PAYMENT_PROVIDERS)
    assert set(ss.STORE_PLATFORM.values()) <= set(PURCHASE_PLATFORMS)
    assert ss.STORE_ENVIRONMENTS == ("sandbox", "production")


def test_every_priced_tier_has_one_product_per_cycle_and_contract_and_free_tiers_have_none():
    assert set(ss.STORE_PURCHASABLE_PLAN_CODES) == set(PRICED) == {
        "individual_owner", "private_owner_plus", "service_provider_premium",
        "trainer_no_lesson", "trainer_lesson_15", "trainer_lesson_50",
        "starter_barn", "advanced_barn", "elite_barn",
    }
    assert ss.CONTRACT_ONLY_PLAN_CODES == {"enterprise", "community_program"}
    catalog = ss.store_product_catalog()
    # One product per cycle the stores sell: monthly on every priced tier,
    # annual on the six whose annual fits Apple's ceiling, six-month on the
    # two that sell it instead (D-14; test_six_month_billing_cycle.py pins the
    # per-tier detail).
    assert len(catalog) == 2 * len(PRICED) - 1
    for row in catalog:
        plan = plan_by_code(row["plan_code"])
        assert row["billing_cycle"] in ss.store_billing_cycles(row["plan_code"])
        assert row["amount_cents"] == plan[f"{row['billing_cycle']}_price_cents"], row  # web parity
        assert row["product_id"] == f"com.equinesync.app.{row['plan_code']}.{row['billing_cycle']}"
        assert row["stores"] == ["app_store", "play"]
        assert ss.parse_store_product_id(row["product_id"]) == (row["plan_code"], row["billing_cycle"])
    for code in ("free", "service_provider_free", "enterprise", "community_program"):
        with pytest.raises(ValueError):
            ss.store_product_id(code, "monthly")
    for bad in ("com.equinesync.app.enterprise.monthly", "com.equinesync.app.starter_barn.weekly",
                "com.other.app.starter_barn.monthly", "", "starter_barn.monthly"):
        with pytest.raises(ValueError):
            ss.parse_store_product_id(bad)
    # legacy aliases resolve to the canonical code
    assert ss.parse_store_product_id("com.equinesync.app.trainer_lessons_15.annual") == ("trainer_lesson_15", "annual")


def test_the_plan_shape_and_billing_channels_carry_the_store_products():
    starter = plan_to_subscription_plan_shape(plan_by_code("starter_barn"))
    assert starter["billing_channels"] == ["stripe", "apple", "google"]
    assert starter["store_monthly_product_id"] == "com.equinesync.app.starter_barn.monthly"
    assert starter["store_annual_product_id"] == "com.equinesync.app.starter_barn.annual"
    assert starter["apple_monthly_product_id"] == starter["store_monthly_product_id"]
    enterprise = plan_to_subscription_plan_shape(plan_by_code("enterprise"))
    assert enterprise["billing_channels"] == ["manual", "comped"]
    assert enterprise["store_monthly_product_id"] is None
    free = plan_to_subscription_plan_shape(plan_by_code("free"))
    assert free["store_annual_product_id"] is None


# ---------------------------------------------------------------------------
# The row a store purchase produces
# ---------------------------------------------------------------------------

def test_a_store_purchase_row_is_provider_neutral_and_never_carries_the_raw_transaction_id():
    row = ss.subscription_row_from_store_purchase(
        account_id="individual_owner_u-1", owner_user_id="u-1", store="play",
        product_id="com.equinesync.app.private_owner_plus.annual", status="active",
        environment="sandbox", current_period_start="2026-09-11T00:00:00+00:00",
        current_period_end="2027-09-11T00:00:00+00:00", raw_transaction_id=RAW_TRANSACTION,
        now="2026-09-11T00:00:01+00:00",
    )
    assert row["id"] == "store_individual_owner_u-1" and row["barn_id"] == "individual_owner_u-1"
    assert (row["billing_provider"], row["purchase_platform"], row["store"]) == ("google", "android", "play")
    assert row["plan_tier_code"] == "private_owner_plus" and row["billing_cycle"] == "annual"
    assert row["amount_cents"] == plan_by_code("private_owner_plus")["annual_price_cents"]
    assert row["store_environment"] == "sandbox"
    assert row["entitlements_snapshot"] == plan_by_code("private_owner_plus")["feature_limits"]
    assert row["stripe_subscription_id"] is None and row["stripe_customer_id"] is None and row["stripe_price_id"] is None
    assert RAW_TRANSACTION not in repr(row)
    assert row["store_transaction_hash"] == ss.transaction_hash(RAW_TRANSACTION) and len(row["store_transaction_hash"]) == 16
    assert ss.transaction_hash(None) is None
    # the Phase 15R projections read it without change
    account = account_subscription_shape(row)
    assert (account["billing_provider"], account["purchase_platform"]) == ("google", "android")
    assert account["store_product_id"] == row["store_product_id"] and account["stripe_subscription_id"] is None
    limits = subscription_to_account_limits_shape(subscription=row)
    assert limits["plan_code"] == "private_owner_plus" and limits["purchase_platform"] == "android"
    assert limits["store_transaction_hash"] == row["store_transaction_hash"]
    channel = normalize_billing_channel({k: v for k, v in row.items() if k != "billing_provider"})
    assert (channel["billing_provider"], channel["purchase_channel"]) == ("google", "android")
    assert channel["platform_access"] == {"web_app": True, "ios_app": True, "android_app": True}
    apple = ss.subscription_row_from_store_purchase(
        account_id="a", owner_user_id="u", store="app_store", product_id="com.equinesync.app.elite_barn.monthly",
        status="trialing", environment="production",
    )
    assert (apple["billing_provider"], apple["purchase_platform"]) == ("apple", "ios")
    for bad in (dict(store="amazon"), dict(environment="staging"), dict(product_id="com.equinesync.app.free.monthly")):
        kwargs = dict(account_id="a", owner_user_id="u", store="play",
                      product_id="com.equinesync.app.starter_barn.monthly", status="active", environment="sandbox")
        kwargs.update(bad)
        with pytest.raises(ValueError):
            ss.subscription_row_from_store_purchase(**kwargs)


# ---------------------------------------------------------------------------
# The one-active-subscription rule
# ---------------------------------------------------------------------------

def _stripe_sub(status="active"):
    return {"id": "sub_1", "stripe_subscription_id": "sub_1", "stripe_customer_id": "cus_1",
            "plan_tier_code": "starter_barn", "status": status}


def test_one_active_subscription_per_account_from_one_source():
    store_row = ss.subscription_row_from_store_purchase(
        account_id="barn-1", owner_user_id="u", store="app_store",
        product_id="com.equinesync.app.starter_barn.monthly", status="active", environment="sandbox")
    # a store purchase against an active Stripe subscription conflicts, and the reverse
    conflict = ss.active_source_conflict(_stripe_sub(), "apple")
    assert conflict["code"] == "subscription_source_conflict"
    assert (conflict["active_provider"], conflict["requested_provider"]) == ("stripe", "apple")
    assert conflict["manage_through"] == "web billing (Stripe)" and "Stripe" in conflict["message"]
    reverse = ss.active_source_conflict(store_row, "stripe")
    assert reverse["active_provider"] == "apple" and reverse["manage_through"] == "the App Store"
    # the two stores are different sources too
    assert ss.active_source_conflict(store_row, "google")["active_provider"] == "apple"
    # the same source never conflicts with itself (renewal, product change)
    assert ss.active_source_conflict(store_row, "apple") is None
    assert ss.active_source_conflict(_stripe_sub(), "stripe") is None
    # past_due still counts as active (the source is still collecting); canceled does not
    assert ss.active_source_conflict(_stripe_sub("past_due"), "google") is not None
    assert ss.active_source_conflict(_stripe_sub("canceled"), "google") is None
    assert ss.active_source_conflict(_stripe_sub("cancelled"), "apple") is None
    # manual, comped, and free rows are replaceable by any source; nothing never conflicts
    assert ss.active_source_conflict({"id": "free_b", "plan_tier_code": "free", "status": "active",
                                      "billing_provider": "manual"}, "google") is None
    assert ss.active_source_conflict({"id": "c", "plan_tier_code": "enterprise", "status": "active",
                                      "billing_provider": "comped"}, "stripe") is None
    assert ss.active_source_conflict(None, "apple") is None
    with pytest.raises(ValueError):
        ss.active_source_conflict(_stripe_sub(), "manual")
    assert ss.is_store_subscription(store_row) and not ss.is_store_subscription(_stripe_sub())
    assert ss.manage_through_for(store_row) == "the App Store" and ss.manage_through_for(None) == "EquineSync"


# ---------------------------------------------------------------------------
# The rule at the routes: checkout and the Stripe portal answer 409
# ---------------------------------------------------------------------------

def _matches(doc: Dict[str, Any], query: Dict[str, Any]) -> bool:
    return all(doc.get(k) == v for k, v in (query or {}).items())


class _Coll:
    def __init__(self, rows=None):
        self.rows: List[Dict[str, Any]] = list(rows or [])

    async def find_one(self, query, projection=None):
        for row in self.rows:
            if _matches(row, query):
                return {k: v for k, v in row.items() if k != "_id"}
        return None

    def find(self, query, projection=None):
        rows = [{k: v for k, v in row.items() if k != "_id"} for row in self.rows if _matches(row, query)]
        cursor = type("Cursor", (), {})()

        async def to_list(length=None):
            return rows

        cursor.to_list = to_list
        return cursor

    async def insert_one(self, doc):
        self.rows.append(dict(doc))

    def find(self, query, projection=None):
        # 15 Nov 2026: GET /subscriptions/me reads an account's rows to say whether a paid Stripe plan is in force.
        rows = [{k: v for k, v in row.items() if k != "_id"} for row in self.rows if _matches(row, query)]

        class _Cursor:
            async def to_list(self, length=None):
                return rows
        return _Cursor()

    async def count_documents(self, query):
        return sum(1 for r in self.rows if _matches(r, query))

    async def update_one(self, query, update, upsert=False):
        for row in self.rows:
            if _matches(row, query):
                row.update(update.get("$set", {}))
                return
        if upsert:
            doc = dict(query)
            doc.update(update.get("$setOnInsert", {}))
            doc.update(update.get("$set", {}))
            self.rows.append(doc)


class _DB:
    def __init__(self):
        self._colls: Dict[str, _Coll] = {}

    def __getattr__(self, name):
        if name.startswith("_"):
            raise AttributeError(name)
        return self._colls.setdefault(name, _Coll())


MANAGER = {"id": "u-mgr", "role": "barn_manager", "barn_id": "barn-1", "email": "m@x.test"}


def _client(db: _DB, user: Dict[str, Any]) -> TestClient:
    async def get_current_user():
        return dict(user)
    app = FastAPI()
    app.include_router(build_router(db=db, get_current_user=get_current_user), prefix="/api")
    return TestClient(app)


def _seed_store_subscription(db: _DB, barn_id: str, owner_user_id: str, store: str = "play"):
    row = ss.subscription_row_from_store_purchase(
        account_id=barn_id, owner_user_id=owner_user_id, store=store,
        product_id="com.equinesync.app.starter_barn.monthly", status="active", environment="sandbox")
    db.subscriptions.rows.append(row)
    db.barns.rows.append({"id": barn_id, "name": "Barn", "subscription_id": row["id"],
                          "subscription_tier_code": "starter_barn", "stripe_customer_id": "cus_old"})
    return row


def test_checkout_answers_409_while_a_store_subscription_is_active_and_the_free_path_is_untouched(monkeypatch):
    monkeypatch.setenv("STRIPE_API_KEY", "sk_test_placeholder")
    db = _DB()
    _seed_store_subscription(db, "barn-1", "u-mgr")
    db.plans.rows.append({**plan_by_code("starter_barn"), "active": True,
                          "stripe_price_id_monthly": "price_m", "stripe_price_id_annual": "price_a"})
    client = _client(db, MANAGER)
    r = client.post("/api/subscriptions/checkout", json={
        "plan_tier_code": "starter_barn", "billing_cycle": "monthly", "origin_url": "http://localhost:3000"})
    assert r.status_code == 409, r.text
    detail = r.json()["detail"]
    assert detail["code"] == "subscription_source_conflict"
    assert detail["active_provider"] == "google" and detail["manage_through"] == "Google Play"
    assert "sk_test" not in r.text and "cus_old" not in r.text
    # A free finalize never replaces an active paid plan, store-billed included (security fix,
    # 27 Oct 2026): it answers 409 instead of writing the free pointer over the store's.
    r2 = client.post("/api/subscriptions/checkout",
                     json={"plan_tier_code": "free", "billing_cycle": "monthly", "origin_url": "http://localhost:3000"})
    assert r2.status_code == 409, r2.text


def test_the_stripe_portal_answers_409_for_a_store_sourced_subscription_and_me_names_the_manager():
    db = _DB()
    _seed_store_subscription(db, "barn-1", "u-mgr", store="app_store")
    client = _client(db, MANAGER)
    r = client.post("/api/subscriptions/customer-portal", json={"origin_url": "http://localhost:3000"})
    assert r.status_code == 409, r.text
    assert r.json()["detail"]["manage_through"] == "the App Store"
    me = client.get("/api/subscriptions/me")
    assert me.status_code == 200, me.text
    sub = me.json()["subscription"]
    assert sub["billing_provider"] == "apple" and sub["manage_through"] == "the App Store"
    assert sub["store_product_id"] == "com.equinesync.app.starter_barn.monthly"
    for forbidden in ("stripe_subscription_id", "stripe_customer_id", "stripe_price_id", "id"):
        assert forbidden not in sub
    assert RAW_TRANSACTION not in me.text

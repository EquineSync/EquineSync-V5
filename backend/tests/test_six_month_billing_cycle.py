"""The six-month billing period (FD-2026-09-14-01; Cowork hand-off D-13 / D-14, 14 Sep 2026).

Apple's US price list for auto-renewable subscriptions ends at $1,000.00, so
the annual prices of Advanced Barn ($1,499), Elite Barn ($2,999), and Trainer +
Lesson Program 50 ($1,799) cannot be entered in App Store Connect. The
catalog gains a third period, ``six_month``, on the two tiers where a
six-month price fits under the ceiling (Rule A: five times monthly, rounded
up to an Apple price point), sold at the same price on the web (Stripe,
interval month x 6) and in both stores (``com.equinesync.app.<tier>.six_month``).
Elite Barn fits no six-month price and sells monthly only in the stores; the
three affected annual prices stay web-only.

Pinned here: the catalog values and the per-tier period sets; the store
product catalogue and the tolerant inbound mapping; the row a six-month
store purchase produces; the production boot check's coverage of the two
new Stripe Prices (env names, amount, interval month x 6); the checkout
route's acceptance of the cycle; the plan shapes; and the admin
monthly-equivalent maths.
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from typing import Any, Dict, List

import pytest
import stripe
from fastapi import FastAPI
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from core import billing_provisioning as bp  # noqa: E402
from core import store_subscriptions as ss  # noqa: E402
from core.entitlements import plan_by_code, plan_to_subscription_plan_shape  # noqa: E402
from routes.admin_billing import _monthly_equivalent_cents  # noqa: E402
from routes.subscriptions import _plan_to_public, build_router  # noqa: E402

SIX_MONTH_TIERS = {"advanced_barn": 74999, "trainer_lesson_50": 89999}
ADVANCED_ENV = "STRIPE_PRICE_ADVANCED_BARN_SIX_MONTH"
TRAINER_50_ENV = "STRIPE_PRICE_TRAINER_LESSON_50_SIX_MONTH"
PREMIUM_ENV = ("STRIPE_PRICE_SERVICE_PROVIDER_PREMIUM_MONTHLY", "STRIPE_PRICE_SERVICE_PROVIDER_PREMIUM_ANNUAL")


# ---------------------------------------------------------------------------
# The catalog: which tiers price which periods, and at what
# ---------------------------------------------------------------------------

def test_the_catalog_prices_six_months_on_the_two_tiers_under_the_ceiling_and_nowhere_else():
    assert bp.BILLING_CYCLES == ("monthly", "six_month", "annual")
    assert bp.CYCLE_STRIPE_RECURRING["six_month"] == ("month", 6)
    assert bp.CYCLE_MONTHS == {"monthly": 1, "six_month": 6, "annual": 12}
    for tier in bp.PLAN_CATALOG:
        code = tier["tier_code"]
        six = bp.plan_price_cents(tier, "six_month")
        if code in SIX_MONTH_TIERS:
            assert six == SIX_MONTH_TIERS[code], code
            # Rule A: five times monthly, rounded up to the next Apple .99 point, under the cap.
            assert 5 * tier["monthly_price_cents"] <= six < 100000
            assert bp.plan_billing_cycles(tier) == ("monthly", "six_month", "annual")
        else:
            assert six is None, code
            assert "six_month" not in bp.plan_billing_cycles(tier)
    with pytest.raises(ValueError):
        bp.plan_price_cents(plan_by_code("advanced_barn"), "quarterly")


def test_service_provider_premium_annual_is_an_apple_price_point_on_web_and_store_alike():
    """D-13 (founder, 14 Sep 2026): $180.00 is not an Apple price point, and
    parity means one price, so the catalog carries $179.99 and the store
    product, the Stripe Price, and the row all follow it."""
    premium = plan_by_code("service_provider_premium")
    assert premium["annual_price_cents"] == 17999 and premium["monthly_price_cents"] == 1500
    assert ss.store_amount_cents("service_provider_premium", "annual") == 17999
    stripe_shaped = {"unit_amount": 17999, "currency": "usd", "active": True,
                     "recurring": {"interval": "year", "interval_count": 1}}
    assert bp._price_catalog_mismatch(premium, "annual", stripe_shaped) is None
    assert bp._price_catalog_mismatch(premium, "annual", {**stripe_shaped, "unit_amount": 18000}) == "amount 18000 (catalog 17999)"


def test_the_stores_sell_six_month_instead_of_annual_on_those_tiers_and_monthly_only_on_elite():
    by_code = {t["tier_code"]: t for t in bp.PLAN_CATALOG}
    assert bp.plan_store_billing_cycles(by_code["advanced_barn"]) == ("monthly", "six_month")
    assert bp.plan_store_billing_cycles(by_code["trainer_lesson_50"]) == ("monthly", "six_month")
    assert bp.plan_store_billing_cycles(by_code["elite_barn"]) == ("monthly",)
    # Elite Barn keeps its annual price on the web; 5 x monthly would exceed the ceiling.
    assert by_code["elite_barn"]["annual_price_cents"] == 299900 and 5 * by_code["elite_barn"]["monthly_price_cents"] > 100000
    for code in ("individual_owner", "private_owner_plus", "service_provider_premium",
                 "starter_barn", "trainer_no_lesson", "trainer_lesson_15"):
        assert bp.plan_store_billing_cycles(by_code[code]) == ("monthly", "annual"), code


# ---------------------------------------------------------------------------
# Store product ids: what the founder creates, and what the webhook accepts
# ---------------------------------------------------------------------------

def test_the_store_product_catalogue_lists_seventeen_products_with_six_month_ids_for_two_tiers():
    catalog = ss.store_product_catalog()
    ids = {row["product_id"]: row for row in catalog}
    assert len(catalog) == 17
    assert ids["com.equinesync.app.advanced_barn.six_month"]["amount_cents"] == 74999
    assert ids["com.equinesync.app.trainer_lesson_50.six_month"]["amount_cents"] == 89999
    for code in ("advanced_barn", "elite_barn", "trainer_lesson_50"):
        assert f"com.equinesync.app.{code}.annual" not in ids, code       # web-only
    assert "com.equinesync.app.elite_barn.six_month" not in ids
    assert "com.equinesync.app.starter_barn.six_month" not in ids
    assert {row["billing_cycle"] for row in catalog} == {"monthly", "six_month", "annual"}
    assert ss.store_billing_cycles("elite_barn") == ("monthly",)
    assert ss.priced_billing_cycles("elite_barn") == ("monthly", "annual")


def test_inbound_product_ids_resolve_for_every_web_priced_cycle_and_reject_unpriced_ones():
    assert ss.parse_store_product_id("com.equinesync.app.advanced_barn.six_month") == ("advanced_barn", "six_month")
    assert ss.parse_store_product_id("com.equinesync.app.trainer_lessons_50.six_month") == ("trainer_lesson_50", "six_month")
    # Tolerant: the unpriced annual products still exist in App Store Connect; if Apple
    # later enables the price point, a purchase of one resolves instead of being dropped.
    assert ss.parse_store_product_id("com.equinesync.app.elite_barn.annual") == ("elite_barn", "annual")
    for bad in ("com.equinesync.app.starter_barn.six_month", "com.equinesync.app.elite_barn.six_month",
                "com.equinesync.app.advanced_barn.quarterly"):
        with pytest.raises(ValueError):
            ss.parse_store_product_id(bad)
    with pytest.raises(ValueError):
        ss.store_product_id("starter_barn", "six_month")
    assert ss.store_amount_cents("trainer_lesson_50", "six_month") == 89999


def test_a_six_month_store_purchase_row_carries_the_cycle_and_the_parity_amount():
    row = ss.subscription_row_from_store_purchase(
        account_id="barn-6", owner_user_id="u-6", store="app_store",
        product_id="com.equinesync.app.advanced_barn.six_month", status="active", environment="sandbox",
        current_period_start="2026-09-14T00:00:00+00:00", current_period_end="2027-03-14T00:00:00+00:00",
        raw_transaction_id="2000000123456789")
    assert row["plan_tier_code"] == "advanced_barn" and row["billing_cycle"] == "six_month"
    assert row["amount_cents"] == 74999 and row["billing_provider"] == "apple" and row["purchase_platform"] == "ios"
    assert "2000000123456789" not in str(row)


# ---------------------------------------------------------------------------
# Plan shapes: the public catalog and the subscription_plans projection
# ---------------------------------------------------------------------------

def test_the_subscription_plan_shape_carries_the_six_month_slot_and_the_store_cycle_sets():
    advanced = plan_to_subscription_plan_shape({**plan_by_code("advanced_barn"), "stripe_price_id_six_month": "price_six"})
    assert advanced["six_month_amount"] == 74999 and advanced["stripe_six_month_price_id"] == "price_six"
    assert advanced["store_six_month_product_id"] == "com.equinesync.app.advanced_barn.six_month"
    assert advanced["apple_six_month_product_id"] == advanced["store_six_month_product_id"]
    assert advanced["store_annual_product_id"] is None                    # annual is web-only
    assert advanced["billing_cycles"] == ["monthly", "six_month", "annual"]
    assert advanced["store_billing_cycles"] == ["monthly", "six_month"]
    elite = plan_to_subscription_plan_shape(plan_by_code("elite_barn"))
    assert elite["six_month_amount"] is None and elite["store_six_month_product_id"] is None
    assert elite["store_annual_product_id"] is None and elite["store_billing_cycles"] == ["monthly"]
    starter = plan_to_subscription_plan_shape(plan_by_code("starter_barn"))
    assert starter["six_month_amount"] is None and starter["store_six_month_product_id"] is None
    assert starter["store_annual_product_id"] == "com.equinesync.app.starter_barn.annual"


def test_the_public_plan_shape_answers_the_six_month_price_and_readiness():
    pub = _plan_to_public({**plan_by_code("advanced_barn"), "id": "advanced_barn",
                           "store_billing_cycles": ["monthly", "six_month"],
                           "stripe_price_id_monthly": "m", "stripe_price_id_six_month": "s"})
    assert pub["six_month_price_cents"] == 74999 and pub["has_six_month"] is True and pub["has_annual"] is False
    assert pub["store_billing_cycles"] == ["monthly", "six_month"]
    other = _plan_to_public({**plan_by_code("starter_barn"), "id": "starter_barn"})
    assert other["six_month_price_cents"] is None and other["has_six_month"] is False


# ---------------------------------------------------------------------------
# Checkout: the cycle is accepted where priced, refused where not
# ---------------------------------------------------------------------------

def _matches(doc: Dict[str, Any], query: Dict[str, Any]) -> bool:
    return all(doc.get(k) == v for k, v in (query or {}).items())


class _Coll:
    def __init__(self):
        self.rows: List[Dict[str, Any]] = []

    async def find_one(self, query, projection=None):
        for row in self.rows:
            if _matches(row, query):
                return dict(row)
        return None

    async def insert_one(self, doc):
        self.rows.append(dict(doc))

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


def _client(db: _DB) -> TestClient:
    async def get_current_user():
        return dict(MANAGER)
    app = FastAPI()
    app.include_router(build_router(db=db, get_current_user=get_current_user), prefix="/api")
    return TestClient(app)


def _checkout(client: TestClient, tier: str, cycle: str):
    return client.post("/api/subscriptions/checkout",
                       json={"plan_tier_code": tier, "billing_cycle": cycle, "origin_url": "http://localhost:3000"})


def test_checkout_accepts_six_month_where_priced_and_names_the_price_that_is_missing(monkeypatch):
    monkeypatch.setenv("STRIPE_API_KEY", "sk_test_placeholder")
    # The route allow-lists origin_url from APP_BASE_URL / FRONTEND_URL; pin it
    # here so the test does not depend on the machine's .env (CI sets neither).
    monkeypatch.setenv("APP_BASE_URL", "http://localhost:3000")
    db = _DB()
    db.barns.rows.append({"id": "barn-1", "name": "Barn", "account_type": "facility"})
    db.plans.rows.append({**plan_by_code("advanced_barn"), "active": True,
                          "stripe_price_id_monthly": "price_m", "stripe_price_id_annual": "price_a"})
    db.plans.rows.append({**plan_by_code("starter_barn"), "active": True,
                          "stripe_price_id_monthly": "price_m", "stripe_price_id_annual": "price_a"})
    client = _client(db)

    # An unknown cycle is a 400 naming all three.
    r = _checkout(client, "advanced_barn", "quarterly")
    assert r.status_code == 400 and "monthly, six_month, annual" in r.json()["detail"]
    # A cycle the tier does not price is a 400, not a provisioning gap.
    r = _checkout(client, "starter_barn", "six_month")
    assert r.status_code == 400 and "not sold on the six_month cycle" in r.json()["detail"]
    # A priced cycle with no Stripe Price yet is the provisioning gap the UI hides behind has_six_month.
    r = _checkout(client, "advanced_barn", "six_month")
    assert r.status_code == 500 and "cycle=six_month" in r.json()["detail"]


# ---------------------------------------------------------------------------
# Production boot: the two six-month Prices are validated like every other
# ---------------------------------------------------------------------------

class _RecordingCollection:
    def __init__(self):
        self.updates: List[Dict[str, Any]] = []

    async def update_one(self, query, update, upsert=False):
        self.updates.append({"query": query, "update": update, "upsert": upsert})

    async def find_one(self, *a, **k):
        return None


class _ProvisioningDB:
    def __init__(self):
        self.plans = _RecordingCollection()
        self.subscription_plans = _RecordingCollection()
        self.subscription_addons = _RecordingCollection()


def _price(amount_cents: int, interval: str, interval_count: int = 1, **overrides) -> Dict[str, Any]:
    row = {"object": "price", "active": True, "currency": "usd", "unit_amount": amount_cents,
           "recurring": {"interval": interval, "interval_count": interval_count}, "product": "prod_fake"}
    row.update(overrides)
    return row


class _FakePrices:
    def __init__(self, known, calls):
        self.known, self.calls = known, calls

    def retrieve(self, price_id, *a, **k):
        self.calls.append(price_id)
        if price_id not in self.known:
            raise stripe.error.InvalidRequestError(f"No such price: {price_id}", "id")
        # A real stripe-python 15 object, not a dict: subscriptable, no ``.get``.
        # The 17 Sep 2026 rehearsal boot crashed on exactly that difference.
        return stripe.Price.construct_from({"id": price_id, **self.known[price_id]}, "sk_test_fake")


class _FakeStripe:
    def __init__(self, known):
        self.calls: List[str] = []
        self.v1 = type("V1", (), {})()
        self.v1.prices = _FakePrices(known, self.calls)


def _all_prices() -> Dict[str, Dict[str, Any]]:
    """Every live-map Price at the catalog amount, plus Premium's env-configured pair."""
    cents = {t["tier_code"]: t for t in bp.PLAN_CATALOG}
    prices = {}
    for code, pair in bp.LIVE_STRIPE_PRICE_IDS.items():
        prices[pair["monthly"]] = _price(cents[code]["monthly_price_cents"], "month",
                                         product=bp.LIVE_STRIPE_PRODUCT_IDS[code])
        prices[pair["annual"]] = _price(cents[code]["annual_price_cents"], "year",
                                        product=bp.LIVE_STRIPE_PRODUCT_IDS[code])
    prices["price_prem_m"] = _price(1500, "month")
    prices["price_prem_a"] = _price(17999, "year")
    return prices


def _production_env(monkeypatch, *, six_month: bool = True):
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("STRIPE_API_KEY", "stripe_test_key_placeholder")
    for tier in bp.PLAN_CATALOG:
        for name in bp._price_env_vars(tier["tier_code"]):
            monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv(PREMIUM_ENV[0], "price_prem_m")
    monkeypatch.setenv(PREMIUM_ENV[1], "price_prem_a")
    if six_month:
        monkeypatch.setenv(ADVANCED_ENV, "price_adv_6")
        monkeypatch.setenv(TRAINER_50_ENV, "price_t50_6")


def test_the_six_month_env_names_follow_the_existing_pattern():
    assert bp._price_env_var("advanced_barn", "six_month") == ADVANCED_ENV
    assert bp._price_env_var("trainer_lesson_50", "six_month") == TRAINER_50_ENV
    assert bp._price_env_vars("advanced_barn") == ("STRIPE_PRICE_ADVANCED_BARN_MONTHLY", ADVANCED_ENV,
                                                   "STRIPE_PRICE_ADVANCED_BARN_ANNUAL")
    assert bp._price_env_vars("starter_barn") == ("STRIPE_PRICE_STARTER_BARN_MONTHLY", "STRIPE_PRICE_STARTER_BARN_ANNUAL")
    # Not in the live map yet: the founder records the IDs there once the Prices exist.
    assert "six_month" not in bp.LIVE_STRIPE_PRICE_IDS["advanced_barn"]


def test_production_boot_blocks_when_the_six_month_price_ids_are_missing(monkeypatch):
    _production_env(monkeypatch, six_month=False)
    fake = _FakeStripe(_all_prices())
    monkeypatch.setattr(bp, "stripe_client", lambda api_key=None: fake)
    db = _ProvisioningDB()

    with pytest.raises(RuntimeError) as ex:
        asyncio.run(bp.ensure_stripe_catalog(db))

    message = str(ex.value)
    assert "required Stripe Price IDs missing" in message
    assert ADVANCED_ENV in message and TRAINER_50_ENV in message
    assert "LIVE_STRIPE_PRICE_IDS[advanced_barn].six_month" in message
    assert "MONTHLY" not in message and "ANNUAL" not in message       # nothing else is missing
    assert fake.calls == [] and db.plans.updates == []


def test_production_boot_validates_the_six_month_prices_and_stores_them_on_the_plan_rows(monkeypatch):
    _production_env(monkeypatch)
    prices = {**_all_prices(),
              "price_adv_6": _price(74999, "month", 6, product=bp.LIVE_STRIPE_PRODUCT_IDS["advanced_barn"]),
              "price_t50_6": _price(89999, "month", 6, product=bp.LIVE_STRIPE_PRODUCT_IDS["trainer_lesson_50"])}
    fake = _FakeStripe(prices)
    monkeypatch.setattr(bp, "stripe_client", lambda api_key=None: fake)
    db = _ProvisioningDB()

    asyncio.run(bp.ensure_stripe_catalog(db))     # must not raise

    assert {"price_adv_6", "price_t50_6"} <= set(fake.calls)
    advanced = [u for u in db.plans.updates if u["query"] == {"tier_code": "advanced_barn"}][-1]["update"]["$set"]
    assert advanced["stripe_price_id_six_month"] == "price_adv_6" and advanced["six_month_price_cents"] == 74999
    assert advanced["billing_cycles"] == ["monthly", "six_month", "annual"]
    assert advanced["store_billing_cycles"] == ["monthly", "six_month"]
    starter = [u for u in db.plans.updates if u["query"] == {"tier_code": "starter_barn"}][-1]["update"]["$set"]
    assert starter["stripe_price_id_six_month"] is None and starter["six_month_price_cents"] is None
    assert starter["store_billing_cycles"] == ["monthly", "annual"]
    elite = [u for u in db.plans.updates if u["query"] == {"tier_code": "elite_barn"}][-1]["update"]["$set"]
    assert elite["store_billing_cycles"] == ["monthly"] and elite["stripe_price_id_annual"]
    projection = [u for u in db.subscription_plans.updates if u["query"] == {"plan_code": "trainer_lesson_50"}][-1]
    assert projection["update"]["$set"]["stripe_six_month_price_id"] == "price_t50_6"
    assert projection["update"]["$set"]["six_month_amount"] == 89999


@pytest.mark.parametrize("bad_price, expected", [
    (_price(74999, "month", 1), "interval 1 month (catalog 6 month)"),
    (_price(74999, "year", 1), "interval 1 year (catalog 6 month)"),
    (_price(74999, "month", 12), "interval 12 month (catalog 6 month)"),
    (_price(75000, "month", 6), "amount 75000 (catalog 74999)"),
    (_price(74999, "month", 6, active=False), "inactive"),
])
def test_production_boot_blocks_a_six_month_price_that_is_not_six_months_at_the_catalog_amount(monkeypatch, bad_price, expected):
    _production_env(monkeypatch)
    prices = {**_all_prices(), "price_adv_6": bad_price, "price_t50_6": _price(89999, "month", 6)}
    fake = _FakeStripe(prices)
    monkeypatch.setattr(bp, "stripe_client", lambda api_key=None: fake)

    with pytest.raises(RuntimeError) as ex:
        asyncio.run(bp.ensure_stripe_catalog(_ProvisioningDB()))

    message = str(ex.value)
    assert "advanced_barn six_month Price price_adv_6 does not match the catalog" in message
    assert expected in message and "FD-2026-09-11-03" in message


def test_a_development_boot_without_the_six_month_prices_hides_the_cycle_instead_of_blocking(monkeypatch):
    monkeypatch.setenv("APP_ENV", "development")
    monkeypatch.delenv("STRIPE_API_KEY", raising=False)
    for name in (ADVANCED_ENV, TRAINER_50_ENV):
        monkeypatch.delenv(name, raising=False)
    db = _ProvisioningDB()

    asyncio.run(bp.ensure_stripe_catalog(db))

    advanced = [u for u in db.plans.updates if u["query"] == {"tier_code": "advanced_barn"}][-1]["update"]["$set"]
    assert advanced["six_month_price_cents"] == 74999 and advanced["stripe_price_id_six_month"] is None
    assert _plan_to_public({**advanced, "id": "advanced_barn"})["has_six_month"] is False


# ---------------------------------------------------------------------------
# Admin: monthly-equivalent revenue divides a six-month amount by six
# ---------------------------------------------------------------------------

def test_admin_monthly_equivalent_divides_six_month_amounts_by_six():
    assert _monthly_equivalent_cents({"billing_cycle": "six_month", "amount_cents": 74999}) == 12500
    plans = {"trainer_lesson_50": plan_by_code("trainer_lesson_50")}
    assert _monthly_equivalent_cents({"billing_cycle": "six_month", "plan_tier_code": "trainer_lesson_50"}, plans) == 15000
    assert _monthly_equivalent_cents({"billing_cycle": "annual", "amount_cents": 149900}) == 12492
    assert _monthly_equivalent_cents({"billing_cycle": "quarterly", "amount_cents": 100}) == 0


def test_price_catalog_mismatch_reads_a_real_stripe_object():
    """stripe-python 15 responses are StripeObjects without ``.get``; the
    validator must read them as it reads a dict (rehearsal finding, 17 Sep 2026)."""
    tier = next(t for t in bp.PLAN_CATALOG if t["tier_code"] == "advanced_barn")
    good = stripe.Price.construct_from(
        {"id": "price_x", "object": "price", "active": True, "currency": "usd", "unit_amount": 74999,
         "recurring": {"interval": "month", "interval_count": 6}, "product": "prod_x"}, "sk_test_fake")
    assert not hasattr(good, "get")
    assert bp._price_catalog_mismatch(tier, "six_month", good) is None
    bad = stripe.Price.construct_from(
        {"id": "price_y", "object": "price", "active": True, "currency": "usd", "unit_amount": 74999,
         "recurring": {"interval": "month", "interval_count": 1}, "product": "prod_x"}, "sk_test_fake")
    assert "interval 1 month" in bp._price_catalog_mismatch(tier, "six_month", bad)

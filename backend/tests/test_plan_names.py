"""PR G: the three trainer plans' new names, behind FINANCE_FEATURES=plan_names (core/finance_features.PLAN_NAMES).

The lead's plan for it (20 Dec 2026), with the names approved the same day:
- Off, which is the default, every name reads exactly as today.
- On, ``trainer_no_lesson`` is "Trainer", ``trainer_lesson_15`` is "Trainer Lessons 15" and ``trainer_lesson_50`` is
  "Trainer Lessons 50". Every other plan keeps its name, and no plan code changes.
- One switch decides the name everywhere the app shows it: what start-up writes to ``plans`` and
  ``subscription_plans``, ``plan_by_code`` (the emails and the store catalog), the catalog's ``subscription_plans``
  shapes, and the plan screens, which read ``/billing/plans`` and ``/billing/plans-public``.
- We make no Stripe call for it. The three products are renamed by hand to "EquineSync — {new name}"; production
  start-up checks the Prices, never a product's name.

No database, except the plan screens' test, which runs start-up's catalog write and the two routes on real Mongo.
"""
from __future__ import annotations

import asyncio
import os
import re
import uuid
from copy import deepcopy

import httpx
import pytest
from fastapi import FastAPI

from core import billing_provisioning as bp
from core import finance_features
from core.mongo import mongo_client_kwargs

OLD = {
    "trainer_no_lesson": "Trainer - No Lesson Program",
    "trainer_lesson_15": "Trainer + Lesson Program - 15 Participants",
    "trainer_lesson_50": "Trainer + Lesson Program - 50 Participants",
}
NEW = {
    "trainer_no_lesson": "Trainer",
    "trainer_lesson_15": "Trainer Lessons 15",
    "trainer_lesson_50": "Trainer Lessons 50",
}
# The catalog's own names, read once at import, before any test could change anything.
CATALOG_NAMES = {tier["tier_code"]: tier["name"] for tier in bp.PLAN_CATALOG}
OTHERS = sorted(set(CATALOG_NAMES) - set(NEW))

OFF = [None, "", "free_period", "free_period,plan_name", "plan_namess"]
ON = ["plan_names", " Plan_Names ", "free_period, plan_names"]


def switch(monkeypatch, value):
    if value is None:
        monkeypatch.delenv(finance_features.ENV_VAR, raising=False)
    else:
        monkeypatch.setenv(finance_features.ENV_VAR, value)


def expected(on):
    return {**CATALOG_NAMES, **(NEW if on else OLD)}


# --- the switch and the names ---------------------------------------------------------------------------------------

def test_the_switch_is_a_finance_feature_named_plan_names_and_is_off_unless_named():
    assert finance_features.PLAN_NAMES == "plan_names"
    assert not finance_features.enabled(finance_features.PLAN_NAMES, {})
    assert not finance_features.enabled(finance_features.PLAN_NAMES, {"FINANCE_FEATURES": "free_period"})
    assert finance_features.enabled(finance_features.PLAN_NAMES, {"FINANCE_FEATURES": "free_period,plan_names"})


def test_the_catalog_still_holds_todays_names_and_the_new_ones_rename_only_the_three_trainer_plans():
    assert {code: CATALOG_NAMES[code] for code in OLD} == OLD
    assert bp.RENAMED_PLAN_NAMES == NEW
    for code, name in NEW.items():
        # Title Case and three words or fewer, as the lead's rule for a name says.
        words = name.split()
        assert 1 <= len(words) <= 3, name
        assert all(word[0].isupper() or word.isdigit() for word in words), name
        assert name not in CATALOG_NAMES.values(), f"{name!r} is already another plan's name"


@pytest.mark.parametrize("value", OFF)
def test_with_the_switch_off_every_plan_is_named_as_today(monkeypatch, value):
    from core.entitlements import plan_by_code
    switch(monkeypatch, value)
    for tier in bp.PLAN_CATALOG:
        assert bp.plan_name(tier) == CATALOG_NAMES[tier["tier_code"]]
        assert plan_by_code(tier["tier_code"])["name"] == CATALOG_NAMES[tier["tier_code"]]
    for code, name in OLD.items():
        assert plan_by_code(code)["name"] == name


@pytest.mark.parametrize("value", ON)
def test_with_the_switch_on_the_three_trainer_plans_take_their_new_names_and_no_other_plan_changes(monkeypatch, value):
    from core.entitlements import plan_by_code
    switch(monkeypatch, value)
    for code, name in NEW.items():
        assert bp.plan_name(bp._tier(code)) == name
        assert plan_by_code(code)["name"] == name
        assert plan_by_code(code)["tier_code"] == code
    for code in OTHERS:
        assert plan_by_code(code)["name"] == CATALOG_NAMES[code]
    # An alias still finds the plan, under its new name.
    assert plan_by_code("trainer_lessons_15")["name"] == "Trainer Lessons 15"
    # The catalog itself is never changed: the switch decides each read.
    assert {tier["tier_code"]: tier["name"] for tier in bp.PLAN_CATALOG} == CATALOG_NAMES


def test_plan_by_code_hands_out_a_copy_whichever_way_the_switch_is(monkeypatch):
    from core.entitlements import plan_by_code
    for value in ("", "plan_names"):
        switch(monkeypatch, value)
        plan = plan_by_code("trainer_lesson_50")
        plan["name"] = "Changed"
        plan["feature_limits"]["horses"] = -1
        assert bp._tier("trainer_lesson_50")["name"] == OLD["trainer_lesson_50"]
        assert bp._tier("trainer_lesson_50")["feature_limits"]["horses"] == 25


@pytest.mark.parametrize("on", [False, True], ids=["off", "on"])
def test_the_catalogs_subscription_plan_shapes_follow_the_switch(monkeypatch, on):
    from core.entitlements import catalog_subscription_plan_shapes
    switch(monkeypatch, "plan_names" if on else None)
    names = {shape["plan_code"]: shape["display_name"] for shape in catalog_subscription_plan_shapes()}
    assert names == expected(on)


@pytest.mark.parametrize("on", [False, True], ids=["off", "on"])
def test_the_store_catalog_follows_the_switch_and_sells_all_three_trainer_plans(monkeypatch, on):
    from core.store_subscriptions import store_product_catalog
    switch(monkeypatch, "plan_names" if on else None)
    rows = [row for row in store_product_catalog() if row["plan_code"] in NEW]
    assert sorted((row["plan_code"], row["billing_cycle"]) for row in rows) == [
        ("trainer_lesson_15", "annual"), ("trainer_lesson_15", "monthly"),
        ("trainer_lesson_50", "monthly"), ("trainer_lesson_50", "six_month"),
        ("trainer_no_lesson", "annual"), ("trainer_no_lesson", "monthly")]
    assert all(row["stores"] == ["app_store", "play"] for row in rows)
    for row in rows:
        assert row["display_name"] == (NEW if on else OLD)[row["plan_code"]]
        assert row["product_id"] == f"com.equinesync.app.{row['plan_code']}.{row['billing_cycle']}"


# --- the emails -----------------------------------------------------------------------------------------------------

class _NoUsers:
    async def find_one(self, *_args, **_kwargs):
        return None


class _MailDb:
    users = _NoUsers()


@pytest.mark.parametrize("on", [False, True], ids=["off", "on"])
@pytest.mark.parametrize("event", ["trial_will_end", "payment_failed"])
def test_the_subscription_emails_name_the_plan_as_the_switch_says(monkeypatch, on, event):
    from services import subscription_email_dispatcher as dispatcher
    switch(monkeypatch, "plan_names" if on else None)
    for code in NEW:
        sub = {"id": "sub_plan_names", "owner_user_id": "no-such-user", "plan_tier_code": code,
               "billing_cycle": "monthly"}
        variables = asyncio.run(dispatcher._build_variables(_MailDb(), sub, event, "https://example.test"))
        assert variables["plan_name"] == (NEW if on else OLD)[code]


# --- start-up's catalog write ---------------------------------------------------------------------------------------

class _Collection:
    """An upsert as Mongo applies one: ``$set`` on a row that exists, ``$set`` and ``$setOnInsert`` on a new one."""

    def __init__(self):
        self.sets = {}

    async def update_one(self, query, update, upsert=False):
        key = query.get("tier_code") or query.get("plan_code") or query.get("addon_code")
        if key in self.sets:
            self.sets[key].update(update.get("$set") or {})
        elif upsert:
            self.sets[key] = {**(update.get("$setOnInsert") or {}), **(update.get("$set") or {})}

    async def find_one(self, query, *_args, **_kwargs):
        key = query.get("tier_code") or query.get("plan_code") or query.get("addon_code")
        return dict(self.sets[key]) if key in self.sets else None


class _CatalogDb:
    def __init__(self):
        self.plans, self.subscription_plans, self.subscription_addons = _Collection(), _Collection(), _Collection()


def _start_up_without_stripe(monkeypatch, db=None):
    monkeypatch.delenv("STRIPE_API_KEY", raising=False)
    monkeypatch.setenv("APP_ENV", "test")
    db = db or _CatalogDb()
    asyncio.run(bp.ensure_stripe_catalog(db))
    return db


@pytest.mark.parametrize("value", [None, "free_period", "plan_names", "free_period,plan_names"])
def test_start_up_writes_the_name_the_switch_gives_to_plans_and_subscription_plans(monkeypatch, value):
    switch(monkeypatch, value)
    on = value is not None and "plan_names" in value
    db = _start_up_without_stripe(monkeypatch)
    assert {code: row["name"] for code, row in db.plans.sets.items()} == expected(on)
    assert {code: row["display_name"] for code, row in db.subscription_plans.sets.items()} == expected(on)
    # Nothing but the name follows the switch.
    for code in NEW:
        assert db.plans.sets[code]["tier_code"] == db.plans.sets[code]["plan_code"] == code
        assert db.plans.sets[code]["description"] == bp._tier(code)["description"]


@pytest.mark.parametrize("first, then", [("plan_names", None), (None, "plan_names")], ids=["on_then_off", "off_then_on"])
def test_each_start_up_writes_over_the_rows_the_last_one_left(monkeypatch, first, then):
    """The same rows, started up again with the switch changed: the names follow it each time, both ways."""
    switch(monkeypatch, first)
    db = _start_up_without_stripe(monkeypatch)
    assert {code: db.plans.sets[code]["name"] for code in NEW} == (NEW if first else OLD)
    switch(monkeypatch, then)
    _start_up_without_stripe(monkeypatch, db)
    assert {code: db.plans.sets[code]["name"] for code in NEW} == (NEW if then else OLD)
    assert {code: db.subscription_plans.sets[code]["display_name"] for code in NEW} == (NEW if then else OLD)


class _Listed:
    def __init__(self, rows=()):
        self.rows = list(rows)

    def auto_paging_iter(self):
        return iter(self.rows)


class _DevProducts:
    def __init__(self):
        self.created = []

    def list(self, params):
        return _Listed()

    def create(self, params):
        self.created.append(deepcopy(params))
        return {"id": f"prod_new_{params['metadata']['tier_code']}"}


class _DevPrices:
    def list(self, params):
        return _Listed()

    def create(self, params):
        return {"id": f"price_new_{params['metadata']['tier_code']}_{params['metadata']['billing_cycle']}"}


class _DevClient:
    def __init__(self):
        self.v1 = type("V1", (), {})()
        self.v1.products, self.v1.prices = _DevProducts(), _DevPrices()


@pytest.mark.parametrize("on", [False, True], ids=["off", "on"])
def test_a_product_dev_start_up_creates_for_an_unmapped_trainer_plan_is_named_as_the_switch_says(monkeypatch, on):
    switch(monkeypatch, "plan_names" if on else None)
    monkeypatch.delitem(bp.LIVE_STRIPE_PRICE_IDS, "trainer_lesson_15")
    for name in list(os.environ):
        if name.startswith("STRIPE_PRICE_TRAINER_LESSON_15"):
            monkeypatch.delenv(name)
    client, db = _DevClient(), _CatalogDb()
    asyncio.run(bp._provision_dev_catalog(db, client))
    created = {product["metadata"]["tier_code"]: product["name"] for product in client.v1.products.created}
    assert created["trainer_lesson_15"] == f"EquineSync — {(NEW if on else OLD)['trainer_lesson_15']}"
    # Any other plan the map leaves a period of unpriced is created too, each under the name the switch gives it.
    assert created == {code: f"EquineSync — {expected(on)[code]}" for code in created}
    assert db.plans.sets["trainer_lesson_15"]["name"] == (NEW if on else OLD)["trainer_lesson_15"]


class _ProdPrices:
    """Answers ``retrieve`` with the catalog's own Price for each configured id. It has no other method, and the
    client has nothing but ``prices``, so any other Stripe call fails the test."""

    def __init__(self):
        self.by_id, self.retrieved = {}, []
        for tier in bp.PLAN_CATALOG:
            if not tier["stripe_provisioned"]:
                continue
            for cycle, price_id in bp._configured_price_ids(tier["tier_code"]).items():
                interval, count = bp.CYCLE_STRIPE_RECURRING[cycle]
                self.by_id[price_id] = {
                    "id": price_id, "unit_amount": bp.plan_price_cents(tier, cycle), "currency": "usd",
                    "recurring": {"interval": interval, "interval_count": count}, "active": True,
                    "product": bp.LIVE_STRIPE_PRODUCT_IDS.get(tier["tier_code"]),
                }

    def retrieve(self, price_id):
        self.retrieved.append(price_id)
        return self.by_id[price_id]


class _ProdClient:
    def __init__(self):
        self.v1 = type("V1", (), {})()
        self.v1.prices = _ProdPrices()


@pytest.mark.parametrize("on", [False, True], ids=["off", "on"])
def test_production_start_up_checks_only_prices_and_never_a_product_name(monkeypatch, on):
    switch(monkeypatch, "plan_names" if on else None)
    for name in list(os.environ):
        if name.startswith("STRIPE_PRICE_") or name.startswith("STRIPE_PRODUCT_"):
            monkeypatch.delenv(name)
    # A period the live map leaves unpriced is configured as production configures it, by its env var.
    for tier in bp.PLAN_CATALOG:
        if tier["stripe_provisioned"]:
            for cycle, price_id in bp._configured_price_ids(tier["tier_code"]).items():
                if not price_id:
                    monkeypatch.setenv(bp._price_env_var(tier["tier_code"], cycle),
                                       f"price_test_{tier['tier_code']}_{cycle}")
    client, db = _ProdClient(), _CatalogDb()
    asyncio.run(bp._validate_prod_catalog(db, client))
    assert sorted(client.v1.prices.retrieved) == sorted(client.v1.prices.by_id)
    assert {code: row["name"] for code, row in db.plans.sets.items()} == expected(on)
    assert {code: db.plans.sets[code]["stripe_product_id"] for code in NEW} == {
        code: bp.LIVE_STRIPE_PRODUCT_IDS[code] for code in NEW}


# --- the plan screens -----------------------------------------------------------------------------------------------

@pytest.fixture
def screens(mongo_url, _require_mongo, monkeypatch):
    """Start-up's catalog write, then the two plan routes, once for each switch value given, on one database."""
    from motor.motor_asyncio import AsyncIOMotorClient
    monkeypatch.delenv("STRIPE_API_KEY", raising=False)
    monkeypatch.setenv("APP_ENV", "test")

    def run(*values):
        async def go():
            client = AsyncIOMotorClient(mongo_url, serverSelectionTimeoutMS=5000, **mongo_client_kwargs(mongo_url))
            db = client["es_plan_names_" + uuid.uuid4().hex]
            seen = []
            try:
                from routes.subscriptions import build_router

                async def current():
                    return {"id": "u-plan-names", "role": "trainer", "barn_id": "b-plan-names"}
                app = FastAPI()
                app.include_router(build_router(db=db, get_current_user=current), prefix="/api")
                for value in values:
                    switch(monkeypatch, value)
                    await bp.ensure_stripe_catalog(db)
                    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as api:
                        signed_in = await api.get("/api/billing/plans")
                        public = await api.get("/api/billing/plans-public")
                    assert signed_in.status_code == public.status_code == 200, (signed_in.text, public.text)
                    seen.append(({p["tier_code"]: p["name"] for p in signed_in.json()},
                                 {p["tier_code"]: p["name"] for p in public.json()}))
                return seen
            finally:
                await client.drop_database(db.name)
                client.close()
        return asyncio.run(go())
    return run


@pytest.mark.parametrize("value", [None, "free_period", "plan_names"])
def test_the_plan_screens_read_the_name_the_switch_gives(screens, value):
    on = value == "plan_names"
    [(signed_in, public)] = screens(value)
    for code in NEW:
        assert signed_in[code] == public[code] == (NEW if on else OLD)[code]
    for code in set(signed_in) - set(NEW):
        assert signed_in[code] == CATALOG_NAMES[code]


def test_the_plan_screens_follow_the_switch_each_time_the_service_starts_on_the_same_database(screens):
    """Switched on, then off again (a rollback), then on: each start-up writes over the rows the last one left."""
    runs = screens("plan_names", None, "plan_names")
    for (signed_in, public), names in zip(runs, (NEW, OLD, NEW)):
        assert {code: signed_in[code] for code in NEW} == {code: public[code] for code in NEW} == names


# --- what is not ours to change -------------------------------------------------------------------------------------

def test_the_screens_hold_no_copy_of_a_trainer_plans_name():
    """The Billing page, the landing page's prices and sign-up name a plan from the catalog's answer, so nothing in the
    frontend's own code (tests aside, which stand in for that answer) spells either name."""
    import pathlib
    src = pathlib.Path(__file__).resolve().parents[2] / "frontend" / "src"
    assert (src / "pages" / "SubscriptionBilling.jsx").is_file(), "the frontend's source is not where this test reads"
    spelled = re.compile("|".join(re.escape(name) for name in [*OLD.values(), "Trainer Lessons"]))
    found = [str(path.relative_to(src)) for path in src.rglob("*.js*")
             if ".test." not in path.name and spelled.search(path.read_text(encoding="utf-8"))]
    assert found == []

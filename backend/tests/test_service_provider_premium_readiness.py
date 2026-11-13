"""Service Provider Premium — production readiness (founder outline, 8 Sep 2026).

Premium exists in the V5 catalog, signup, landing, checkout eligibility,
and entitlement mapping, but has no live Stripe product or price, and a V5
production boot aborts without one. These tests pin the pieces the
founder's outline asked engineering to prove:

  * production catalog validation BLOCKS when the Premium price IDs are
    missing and PASSES when they are present (and blocks again when a
    configured ID is not a real Stripe Price, or when a configured Price's
    amount, currency, interval, or active flag disagrees with the catalog:
    D-07 of the store-billing rework note, 12 Sep 2026);
  * signup and checkout eligibility for the two provider tiers;
  * the Premium-only entitlement flags versus Free -- and the honest
    finding that no route enforces any of them yet;
  * a Premium subscription never bypasses provider grant checks;
  * the provider operating center no longer calls provider invoices
    "deferred" now that Stripe Connect invoicing shipped.

Fake DB, fake Stripe client, no network. See
docs/SERVICE_PROVIDER_PREMIUM_READINESS.md for the layer map this pins.
"""
from __future__ import annotations

import asyncio
import os
import re
import sys
from pathlib import Path
from typing import Any, Dict, List

import pytest
import stripe
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

os.environ.setdefault("MONGO_URL", "mongodb://localhost:27017/test")
os.environ.setdefault("DB_NAME", "equinesync_test")

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from core import billing_provisioning as bp  # noqa: E402
from core.entitlements import plan_by_code  # noqa: E402
from routes.auth import (  # noqa: E402
    MARKETPLACE_PENDING_REVIEW_ROLES,
    MARKETPLACE_TIERS,
    MODERN_STRIPE_PLAN_TIERS,
)
from routes.service_provider_center import build_router as build_center_router  # noqa: E402
from routes.subscriptions import SELF_SERVICE_ROLE_TIERS, _require_checkout_permission  # noqa: E402

PREMIUM = "service_provider_premium"
FREE = "service_provider_free"
PREMIUM_MONTHLY_ENV = "STRIPE_PRICE_SERVICE_PROVIDER_PREMIUM_MONTHLY"
PREMIUM_ANNUAL_ENV = "STRIPE_PRICE_SERVICE_PROVIDER_PREMIUM_ANNUAL"
PREMIUM_ONLY_FLAGS = ("client_notes", "document_uploads", "advanced_reporting", "messaging")


# ---------------------------------------------------------------------------
# Fakes
# ---------------------------------------------------------------------------

class _RecordingCollection:
    """Enough of a Motor collection for the provisioning upserts."""

    def __init__(self):
        self.updates: List[Dict[str, Any]] = []

    async def update_one(self, query, update, upsert=False):
        self.updates.append({"query": query, "update": update, "upsert": upsert})

    async def find_one(self, *a, **k):
        return None

    async def insert_one(self, doc):
        self.updates.append({"insert": doc})


class _ProvisioningDB:
    def __init__(self):
        self.plans = _RecordingCollection()
        self.subscription_plans = _RecordingCollection()
        self.subscription_addons = _RecordingCollection()


def _price(amount_cents: int, interval: str, **overrides) -> Dict[str, Any]:
    """A flat recurring Stripe Price as ``prices.retrieve`` returns it."""
    row = {"object": "price", "active": True, "currency": "usd", "unit_amount": amount_cents,
           "recurring": {"interval": interval, "interval_count": 1}, "product": "prod_fake"}
    row.update(overrides)
    return row


class _FakePrices:
    def __init__(self, known: Dict[str, Dict[str, Any]], calls: List[str]):
        self.known = known
        self.calls = calls

    def retrieve(self, price_id, *a, **k):
        self.calls.append(price_id)
        if price_id not in self.known:
            raise stripe.error.InvalidRequestError(f"No such price: {price_id}", "id")
        return {"id": price_id, **self.known[price_id]}


class _FakeStripe:
    def __init__(self, known: Dict[str, Dict[str, Any]]):
        self.calls: List[str] = []
        self.v1 = type("V1", (), {})()
        self.v1.prices = _FakePrices(known, self.calls)


def _live_map_price_ids() -> set:
    return {pid for pair in bp.LIVE_STRIPE_PRICE_IDS.values() for pid in pair.values()}


# The six-month Prices (D-14) are env-configured like Premium until the
# founder records them in the live map; every production-shaped test sets
# them so Premium stays the only tier whose IDs are genuinely missing.
SIX_MONTH_ENV = {
    tier_code: bp._price_env_var(tier_code, "six_month")
    for tier_code in ("advanced_barn", "trainer_lesson_50")
}
SIX_MONTH_PRICE_IDS = {tier_code: f"price_test_{tier_code}_six_month" for tier_code in SIX_MONTH_ENV}


def _six_month_prices() -> Dict[str, Dict[str, Any]]:
    cents = {t["tier_code"]: t for t in bp.PLAN_CATALOG}
    return {
        price_id: _price(cents[tier_code]["six_month_price_cents"], "month",
                         recurring={"interval": "month", "interval_count": 6},
                         product=bp.LIVE_STRIPE_PRODUCT_IDS.get(tier_code, "prod_fake"))
        for tier_code, price_id in SIX_MONTH_PRICE_IDS.items()
    }


def _live_map_prices() -> Dict[str, Dict[str, Any]]:
    """Every live-map Price at exactly the catalog's amount and interval, plus
    the env-configured six-month Prices at theirs."""
    cents = {t["tier_code"]: t for t in bp.PLAN_CATALOG}
    prices = {}
    for tier_code, pair in bp.LIVE_STRIPE_PRICE_IDS.items():
        prices[pair["monthly"]] = _price(cents[tier_code]["monthly_price_cents"], "month",
                                         product=bp.LIVE_STRIPE_PRODUCT_IDS.get(tier_code, "prod_fake"))
        prices[pair["annual"]] = _price(cents[tier_code]["annual_price_cents"], "year",
                                        product=bp.LIVE_STRIPE_PRODUCT_IDS.get(tier_code, "prod_fake"))
    prices.update(_six_month_prices())
    return prices


PREMIUM_PRICES = {"price_test_premium_monthly": _price(1500, "month"), "price_test_premium_annual": _price(17999, "year")}


def _clear_price_env(monkeypatch):
    for tier in bp.PLAN_CATALOG:
        for name in bp._price_env_vars(tier["tier_code"]):
            monkeypatch.delenv(name, raising=False)


def _production_env(monkeypatch):
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("STRIPE_API_KEY", "stripe_test_key_placeholder")
    _clear_price_env(monkeypatch)
    for tier_code, env_name in SIX_MONTH_ENV.items():
        monkeypatch.setenv(env_name, SIX_MONTH_PRICE_IDS[tier_code])


# ---------------------------------------------------------------------------
# Production catalog validation, both ways
# ---------------------------------------------------------------------------

def test_premium_is_provisioned_in_the_catalog_but_absent_from_the_live_map():
    tier = next(t for t in bp.PLAN_CATALOG if t["tier_code"] == PREMIUM)
    assert tier["stripe_provisioned"] is True
    assert tier["monthly_price_cents"] == 1500 and tier["annual_price_cents"] == 17999   # D-13: $179.99, an Apple price point
    assert PREMIUM not in bp.LIVE_STRIPE_PRICE_IDS and PREMIUM not in bp.LIVE_STRIPE_PRODUCT_IDS
    assert bp._price_env_vars(PREMIUM) == (PREMIUM_MONTHLY_ENV, PREMIUM_ANNUAL_ENV)


def test_production_boot_blocks_when_premium_price_ids_are_missing(monkeypatch):
    """Required: production boot blocks when the Premium price IDs are missing.

    Every other provisioned tier resolves from the live map, so Premium is
    the ONLY tier the error may name."""
    _production_env(monkeypatch)
    fake = _FakeStripe(_live_map_prices())
    monkeypatch.setattr(bp, "stripe_client", lambda api_key=None: fake)
    db = _ProvisioningDB()

    with pytest.raises(RuntimeError) as ex:
        asyncio.run(bp.ensure_stripe_catalog(db))

    message = str(ex.value)
    assert "Production startup: required Stripe Price IDs missing" in message
    assert PREMIUM_MONTHLY_ENV in message and PREMIUM_ANNUAL_ENV in message
    for tier in bp.PLAN_CATALOG:
        if tier["tier_code"] != PREMIUM and tier["stripe_provisioned"]:
            assert bp._price_env_vars(tier["tier_code"])[0] not in message, tier["tier_code"]
    assert fake.calls == []                  # it never got as far as Stripe
    assert db.plans.updates == []            # and wrote nothing


def test_production_catalog_validates_with_premium_price_ids_present(monkeypatch):
    """Required: production catalog validation passes with the Premium IDs set."""
    _production_env(monkeypatch)
    monkeypatch.setenv(PREMIUM_MONTHLY_ENV, "price_test_premium_monthly")
    monkeypatch.setenv(PREMIUM_ANNUAL_ENV, "price_test_premium_annual")
    fake = _FakeStripe({**_live_map_prices(), **PREMIUM_PRICES})
    monkeypatch.setattr(bp, "stripe_client", lambda api_key=None: fake)
    db = _ProvisioningDB()

    asyncio.run(bp.ensure_stripe_catalog(db))   # must not raise

    # Every provisioned tier's two prices were retrieved, Premium's included
    # (the validator retrieves each ID at least once; some more than once).
    expected_ids = (_live_map_price_ids() | set(SIX_MONTH_PRICE_IDS.values())
                    | {"price_test_premium_monthly", "price_test_premium_annual"})
    assert set(fake.calls) == expected_ids
    # And the local plan row for Premium carries the validated IDs.
    premium_rows = [u for u in db.plans.updates if u["query"] == {"tier_code": PREMIUM}]
    assert premium_rows, "Premium plan row was not upserted"
    stored = premium_rows[-1]["update"]["$set"]
    assert stored["stripe_price_id_monthly"] == "price_test_premium_monthly"
    assert stored["stripe_price_id_annual"] == "price_test_premium_annual"
    assert stored["monthly_price_cents"] == 1500 and stored["annual_price_cents"] == 17999


def test_production_boot_blocks_when_a_premium_price_id_is_not_a_real_stripe_price(monkeypatch):
    _production_env(monkeypatch)
    monkeypatch.setenv(PREMIUM_MONTHLY_ENV, "price_typo")
    monkeypatch.setenv(PREMIUM_ANNUAL_ENV, "price_test_premium_annual")
    fake = _FakeStripe({**_live_map_prices(), "price_test_premium_annual": PREMIUM_PRICES["price_test_premium_annual"]})
    monkeypatch.setattr(bp, "stripe_client", lambda api_key=None: fake)

    with pytest.raises(RuntimeError) as ex:
        asyncio.run(bp.ensure_stripe_catalog(_ProvisioningDB()))

    assert f"{PREMIUM} monthly Price price_typo is not a valid Stripe Price" in str(ex.value)


def test_production_boot_blocks_when_a_configured_price_amount_disagrees_with_the_catalog(monkeypatch):
    """D-07 (store-billing rework note, 12 Sep 2026): the live Premium annual
    Price was found at $150 ("two months free") while the catalog, the web
    page, and the RevenueCat product said $180 (now $179.99, D-13). Existence alone let that boot;
    the amount check refuses it and names both numbers."""
    _production_env(monkeypatch)
    monkeypatch.setenv(PREMIUM_MONTHLY_ENV, "price_test_premium_monthly")
    monkeypatch.setenv(PREMIUM_ANNUAL_ENV, "price_test_premium_annual")
    fake = _FakeStripe({**_live_map_prices(), "price_test_premium_monthly": _price(1500, "month"),
                        "price_test_premium_annual": _price(15000, "year")})
    monkeypatch.setattr(bp, "stripe_client", lambda api_key=None: fake)
    db = _ProvisioningDB()

    with pytest.raises(RuntimeError) as ex:
        asyncio.run(bp.ensure_stripe_catalog(db))

    message = str(ex.value)
    assert f"{PREMIUM} annual Price price_test_premium_annual does not match the catalog" in message
    assert "amount 15000 (catalog 17999)" in message and "FD-2026-09-11-03" in message
    assert not [u for u in db.plans.updates if u["query"] == {"tier_code": PREMIUM}]


@pytest.mark.parametrize("bad_price, expected", [
    (_price(17999, "month"), "interval 1 month (catalog 1 year)"),
    (_price(17999, "year", recurring={"interval": "year", "interval_count": 2}), "interval 2 year (catalog 1 year)"),
    (_price(17999, "year", currency="eur"), "currency eur (catalog usd)"),
    (_price(17999, "year", active=False), "inactive"),
])
def test_production_boot_blocks_when_a_configured_price_is_the_right_amount_but_the_wrong_price(monkeypatch, bad_price, expected):
    _production_env(monkeypatch)
    monkeypatch.setenv(PREMIUM_MONTHLY_ENV, "price_test_premium_monthly")
    monkeypatch.setenv(PREMIUM_ANNUAL_ENV, "price_test_premium_annual")
    fake = _FakeStripe({**_live_map_prices(), "price_test_premium_monthly": _price(1500, "month"),
                        "price_test_premium_annual": bad_price})
    monkeypatch.setattr(bp, "stripe_client", lambda api_key=None: fake)

    with pytest.raises(RuntimeError) as ex:
        asyncio.run(bp.ensure_stripe_catalog(_ProvisioningDB()))

    assert expected in str(ex.value)


def test_the_live_map_prices_are_held_to_the_catalog_amount_too(monkeypatch):
    """The check is not Premium-specific: a live-map tier whose Stripe Price
    drifted from PLAN_CATALOG blocks the boot the same way."""
    _production_env(monkeypatch)
    monkeypatch.setenv(PREMIUM_MONTHLY_ENV, "price_test_premium_monthly")
    monkeypatch.setenv(PREMIUM_ANNUAL_ENV, "price_test_premium_annual")
    prices = {**_live_map_prices(), **PREMIUM_PRICES}
    starter_monthly = bp.LIVE_STRIPE_PRICE_IDS["starter_barn"]["monthly"]
    prices[starter_monthly] = {**prices[starter_monthly], "unit_amount": prices[starter_monthly]["unit_amount"] + 100}
    fake = _FakeStripe(prices)
    monkeypatch.setattr(bp, "stripe_client", lambda api_key=None: fake)

    with pytest.raises(RuntimeError) as ex:
        asyncio.run(bp.ensure_stripe_catalog(_ProvisioningDB()))

    assert f"starter_barn monthly Price {starter_monthly} does not match the catalog: amount" in str(ex.value)


def test_development_boot_does_not_block_on_premium(monkeypatch):
    """The fail-fast is production-only; a dev boot without a Stripe key
    still upserts every catalog row, Premium included, with null IDs."""
    monkeypatch.setenv("APP_ENV", "development")
    monkeypatch.delenv("STRIPE_API_KEY", raising=False)
    _clear_price_env(monkeypatch)
    db = _ProvisioningDB()

    asyncio.run(bp.ensure_stripe_catalog(db))

    premium_rows = [u for u in db.plans.updates if u["query"] == {"tier_code": PREMIUM}]
    assert premium_rows and premium_rows[-1]["update"]["$set"]["stripe_price_id_monthly"] is None


# ---------------------------------------------------------------------------
# Signup and checkout eligibility
# ---------------------------------------------------------------------------

def test_signup_accepts_both_provider_tiers_and_treats_premium_as_a_stripe_plan():
    assert FREE in MARKETPLACE_TIERS and PREMIUM in MARKETPLACE_TIERS
    assert PREMIUM in MODERN_STRIPE_PLAN_TIERS          # pending_payment until Checkout completes
    assert FREE not in MODERN_STRIPE_PLAN_TIERS         # manual, unpaid access
    assert not MARKETPLACE_PENDING_REVIEW_ROLES   # no sign-up role is held for review (founder, 12 Nov 2026)


def test_signup_page_recommends_free_and_maps_both_tiers_to_the_provider_role():
    src = (ROOT / "frontend" / "src" / "pages" / "Signup.jsx").read_text(encoding="utf-8")
    assert 'service_provider: "service_provider_free"' in src
    assert 'service_provider_free: "service_provider"' in src
    assert 'service_provider_premium: "service_provider"' in src
    assert 'new Set(["free", "service_provider_free"])' in src   # the no-card local tiers
    landing = (ROOT / "frontend" / "src" / "pages" / "Landing.jsx").read_text(encoding="utf-8")
    # FF-45-R002 (current provider decision: 15 USD a month, 179.99 USD a year): Landing prints the Provider
    # plan's prices from the catalogue for the periods it offers, never a static figure or Free/Premium copy.
    assert 'plan.tier_code === "service_provider_premium"' in landing
    assert "formatCents(priceCentsForCycle(plan, c))" in landing
    assert "$15/month" not in landing and "premium provider subscription" not in landing
    assert "Free service-provider signup" not in landing


def test_premium_checkout_eligibility_by_role():
    """Required: checkout eligibility for Premium."""
    assert SELF_SERVICE_ROLE_TIERS[PREMIUM] == {"service_provider", "veterinarian", "farrier", "admin", "barn_manager"}
    for role in sorted(SELF_SERVICE_ROLE_TIERS[PREMIUM]):
        _require_checkout_permission({"id": "u", "role": role}, PREMIUM)   # no raise
    for role in ("horse_owner", "rider", "trainer", "groom", "working_student", ""):
        with pytest.raises(HTTPException) as ex:
            _require_checkout_permission({"id": "u", "role": role}, PREMIUM)
        assert ex.value.status_code == 403, role
    # Free is not a checkout tier at all: it has no self-service entry.
    assert FREE not in SELF_SERVICE_ROLE_TIERS


# ---------------------------------------------------------------------------
# Entitlements
# ---------------------------------------------------------------------------

def test_premium_entitlement_flags_versus_free():
    free = plan_by_code(FREE)["feature_limits"]
    premium = plan_by_code(PREMIUM)["feature_limits"]
    for flag in PREMIUM_ONLY_FLAGS:
        assert free[flag] is False, flag
        assert premium[flag] is True, flag
    for shared in ("service_provider_profile", "basic_horse_info", "calendar_visibility",
                   "appointment_scheduling", "calendar_integrations"):
        assert free[shared] is True and premium[shared] is True, shared
    for never in ("medical_records", "api_access", "dedicated_support"):
        assert free[never] is False and premium[never] is False, never


def test_only_verified_premium_flags_are_enforced_in_routes():
    """Founder decision, 8 Sep 2026: Premium capabilities are enforced one at a
    time, and only once each has a route gate, a UI gate, audit coverage, and
    tests (core/provider_entitlements.py VERIFIED_CAPABILITIES). Today that is
    client_notes (provider visit notes) and advanced_reporting (provider
    reports). The other Premium-only flags appear in routes only as read-only
    projections in the subscriptions usage view; they stay disabled for every
    plan until verified. Enforcing another one must
    change this pin deliberately, in the same PR as its gates."""
    routes_dir = BACKEND / "routes"
    hits: Dict[str, List[str]] = {}
    for path in sorted(routes_dir.rglob("*.py")):
        text = path.read_text(encoding="utf-8")
        for flag in PREMIUM_ONLY_FLAGS:
            if re.search(rf"[\"']{flag}[\"']", text):
                hits.setdefault(flag, []).append(path.relative_to(routes_dir).as_posix())
    assert hits == {
        "client_notes": ["service_provider_center.py"],
        # advanced_reporting: verified and enforced in the provider center
        # (core/provider_reports.py); the subscriptions hit is the usage view.
        "advanced_reporting": ["service_provider_center.py", "subscriptions.py"],
        # document_uploads: routes/provider_documents.py gates on
        # core.provider_documents.CAPABILITY (no literal here) and the
        # capability stays outside VERIFIED_CAPABILITIES until the Gate D
        # storage proof, so that gate refuses every plan.
        "messaging": ["subscriptions.py"],
    }, hits
    usage_src = (routes_dir / "subscriptions.py").read_text(encoding="utf-8")
    assert '"messaging": bool(ent.get("messaging"))' in usage_src
    assert '"advanced_reporting": bool(ent.get("advanced_reporting"))' in usage_src


# ---------------------------------------------------------------------------
# Access still depends on grants, never on subscription status
# ---------------------------------------------------------------------------

def _value(doc, key):
    cur = doc
    for part in key.split("."):
        if not isinstance(cur, dict):
            return None
        cur = cur.get(part)
    return cur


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
        elif isinstance(actual, list):
            if expected not in actual:
                return False
        elif actual != expected:
            return False
    return True


class _Cursor:
    def __init__(self, rows):
        self.rows = rows

    def sort(self, field, direction=1):
        self.rows.sort(key=lambda r: str(r.get(field) or ""), reverse=direction < 0)
        return self

    async def to_list(self, length=None):
        return [dict(r) for r in self.rows]


class _Coll:
    def __init__(self, rows=None):
        self.rows = list(rows or [])

    def find(self, query=None, projection=None):
        return _Cursor([r for r in self.rows if _matches(r, query or {})])

    async def find_one(self, query, projection=None):
        for r in self.rows:
            if _matches(r, query or {}):
                return dict(r)
        return None

    async def insert_one(self, doc):
        self.rows.append(dict(doc))


class _CenterDB:
    def __init__(self):
        self.service_providers = _Coll()
        self.horse_provider_assignments = _Coll()
        self.barns = _Coll([{"id": "barn-1", "status": "active"}])
        self.horses = _Coll([{"id": "horse-1", "barn_id": "barn-1", "name": "Comet"}])
        self.vet_records = _Coll([{"id": "vr-1", "horse_id": "horse-1", "barn_id": "barn-1", "date": "2026-09-01"}])
        self.farrier_history = _Coll()
        self.provider_visit_notes = _Coll()
        self.horse_merge_runs = _Coll()   # the operating center reads merged-away profiles' notes


def _center_client(user: Dict[str, Any], db: _CenterDB) -> TestClient:
    async def get_current_user():
        return dict(user)

    counter = {"n": 0}

    def new_id():
        counter["n"] += 1
        return f"note-{counter['n']}"

    app = FastAPI()
    app.include_router(build_center_router(db=db, get_current_user=get_current_user, new_id=new_id), prefix="/api")
    return TestClient(app)


def _provider(tier: str, **overrides) -> Dict[str, Any]:
    # email_verified: a fixture standing for a vet whose inbox is proven, as core.config.inbox_proven reads it.
    row = {"id": "prov-1", "role": "service_provider", "email": "vet@example.test", "email_verified": True,
           "membership_tier": tier, "subscription_status": "active", "barn_id": "barn-1"}
    row.update(overrides)
    return row


def test_subscription_status_never_bypasses_provider_grant_checks():
    """Required: provider access depends on explicit horse-provider
    assignments, not on subscription status."""
    # A Premium provider with NO grant sees nothing and cannot write a note.
    db = _CenterDB()
    premium = _center_client(_provider(PREMIUM), db)
    body = premium.get("/api/service-provider/operating-center").json()
    assert body["counts"] == {"active_grants": 0, "shared_horses": 0, "recent_vet_records": 0,
                              "recent_farrier_records": 0, "visit_notes": 0}
    assert body["shared_horses"] == []
    note = premium.post("/api/service-provider/visit-notes",
                        json={"horse_id": "horse-1", "category": "vet", "title": "Check"})
    assert note.status_code == 404
    assert db.provider_visit_notes.rows == []

    # A Free provider WITH a grant sees the horse. Authoring a note is a
    # Premium capability (8 Sep decision), so the Free provider is refused
    # with premium_required, never with a widened or narrowed grant.
    db.horse_provider_assignments.rows.append({
        "id": "grant-1", "horse_id": "horse-1", "barn_id": "barn-1",
        "provider_user_id": "prov-1", "category": "vet", "status": "active",
    })
    free = _center_client(_provider(FREE), db)
    body = free.get("/api/service-provider/operating-center").json()
    assert body["counts"]["active_grants"] == 1 and body["counts"]["shared_horses"] == 1
    assert body["shared_horses"][0]["name"] == "Comet"
    assert body["recent_vet_records"][0]["id"] == "vr-1"
    note = free.post("/api/service-provider/visit-notes",
                     json={"horse_id": "horse-1", "category": "vet", "title": "Check"})
    assert note.status_code == 403 and note.json()["detail"]["code"] == "premium_required"
    assert db.provider_visit_notes.rows == []

    # A Premium provider WITH the grant can write the note.
    premium_granted = _center_client(_provider(PREMIUM, subscription_status="active"), db)
    note = premium_granted.post("/api/service-provider/visit-notes",
                                json={"horse_id": "horse-1", "category": "vet", "title": "Check"})
    assert note.status_code == 200, note.text
    assert db.provider_visit_notes.rows[0]["horse_id"] == "horse-1"

    # A revoked grant closes access again, whatever the plan says.
    db.horse_provider_assignments.rows[0]["status"] = "revoked"
    body = _center_client(_provider(PREMIUM), db).get("/api/service-provider/operating-center").json()
    assert body["counts"]["shared_horses"] == 0


def test_non_provider_roles_are_refused_regardless_of_plan():
    for role in ("horse_owner", "trainer", "admin", "rider"):
        client = _center_client(_provider(PREMIUM, role=role), _CenterDB())
        assert client.get("/api/service-provider/operating-center").status_code == 403, role


# ---------------------------------------------------------------------------
# Cleanup: the provider center no longer calls invoicing "deferred"
# ---------------------------------------------------------------------------

def test_provider_center_reports_invoicing_as_available_not_deferred():
    body = _center_client(_provider(FREE), _CenterDB()).get("/api/service-provider/operating-center").json()
    assert "provider_invoices" not in body["deferred"]
    assert body["available"]["provider_invoices"].startswith("/service-provider/invoices")
    # FF-26-R006: documents and messaging shipped as verified Premium
    # capabilities, so they are reported as available, never deferred.
    assert body["deferred"] == {}
    assert {"provider_documents", "provider_messaging"} <= set(body["available"])
    src = (BACKEND / "routes" / "service_provider_center.py").read_text(encoding="utf-8")
    assert "RF12 billing/payment/provider invoice truth" not in src

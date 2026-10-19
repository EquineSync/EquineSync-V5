"""P01-F (ADM-008): one recurring-revenue contract for both admin surfaces.

Founder decision D-06 (accepted with amendments 15 Oct 2026) and the near-term
population rule of D-01c (18 Oct 2026). The fixtures and the independent
expected totals are `docs/admin_portal/APG-00_FIXTURES.md` §2 (revised 19 Oct
2026); the contract is `core/recurring_revenue.py`.

Simulated eligible customers exist only here, as in-memory rows the real route
code reads through the shared fake database; nothing is written to any
database. The real-database harness (EX-1 … EX-4) proves exclusion only.

RR-1 … RR-27  per-fixture verdict (basis, value, currency, reasons, disposition)
RR-T          the summary over the 27 fixtures equals the independent totals
RR-D          the portal KPI route returns the headline and the summary
RR-O          the billing overview returns the same summary (the two surfaces agree)
RR-S          the subscription projection carries the per-row verdict
RR-R          rounding: half-up per subscription, then sum (never half-to-even)
RR-Z          an explicit zero never falls back to the catalog
RR-U          a failed read is unavailable (null, named), never 0 (P01-G kept)
RR-L          the legacy helper still answers its pinned cases and is not read by a surface
PR-1 … PR-11  the Stripe projection: currency, live mode and recurring discount
PR-H          the subscription.updated handler writes those fields on the row
EX-1, EX-2    real-database harness: provenance rows excluded; a classified
              customer with a provenance marker is unknown
EX-3          refusal outside a test database
EX-4          owner markers and platform roles (in-process)
"""
from __future__ import annotations

import asyncio
import copy
import os
import sys
import uuid
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

os.environ.setdefault("MONGO_URL", "mongodb://localhost:27017/test")
os.environ.setdefault("DB_NAME", "equinesync_test")

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
for p in (BACKEND, BACKEND / "tests"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from test_owner_sees_everything import _RichDB  # noqa: E402

from core import recurring_revenue as rr  # noqa: E402
from routes import admin_billing  # noqa: E402
from routes.admin_portal import build_router as build_portal_router  # noqa: E402
from routes.admin_portal import dashboard as dashboard_mod  # noqa: E402
from routes import subscriptions_webhook_handlers as producer  # noqa: E402

PLATFORM = {"id": "es-platform", "role": "admin", "platform_role": "platform_admin", "barn_id": "hq",
            "email": "p@equinesync.test", "full_name": "Platform"}
LABEL = "Provisional — derived exclusions; classification incomplete"


# ---------------------------------------------------------------------------
# The §2 fixtures (in-memory only)
# ---------------------------------------------------------------------------

def _row(fx: str, **fields):
    base = {"fixture_id": fx, "id": f"sub_test_{fx}", "stripe_subscription_id": f"sub_test_{fx}",
            "owner_user_id": "FX-U-CUST-OWNER", "barn_id": "FX-B-1", "account_id": "FX-B-1",
            "status": "active", "billing_cycle": "monthly", "amount_cents": 9999, "currency": "usd",
            "recurring_discount_cents": 0, "provider_livemode": True, "population": "customer",
            "created_at": "2026-10-01T00:00:00+00:00"}
    base.update(fields)
    for k in [k for k, v in list(base.items()) if v is _ABSENT]:
        del base[k]
    return base


_ABSENT = object()


def fixture_subscriptions():
    return [
        _row("FX-S-MONTHLY"),
        _row("FX-S-SIX", billing_cycle="six_month", amount_cents=74999),
        _row("FX-S-ANNUAL", billing_cycle="annual", amount_cents=149900),
        _row("FX-S-HALF", billing_cycle="six_month", amount_cents=74991),
        _row("FX-S-DISCOUNT", recurring_discount_cents=2000),
        _row("FX-S-DISC-ANNUAL", billing_cycle="annual", amount_cents=149900, recurring_discount_cents=29980),
        _row("FX-S-DISC-UNKNOWN", recurring_discount_cents=_ABSENT),
        _row("FX-S-ZERO", amount_cents=0, recurring_discount_cents=_ABSENT, currency=_ABSENT),
        _row("FX-S-ZERO-PLAN", amount_cents=0, plan_tier_code="fx_plan_1"),
        _row("FX-S-NOAMOUNT", amount_cents=_ABSENT, recurring_discount_cents=_ABSENT, currency=_ABSENT,
             plan_tier_code="fx_plan_1"),
        _row("FX-S-NOAMOUNT-SIX", billing_cycle="six_month", amount_cents=_ABSENT, recurring_discount_cents=_ABSENT,
             currency=_ABSENT, plan_tier_code="fx_plan_1"),
        _row("FX-S-NOAMOUNT-NOPLAN", amount_cents=_ABSENT, recurring_discount_cents=_ABSENT, currency=_ABSENT,
             plan_tier_code="fx_plan_none"),
        _row("FX-S-NOCURRENCY", currency=_ABSENT),
        _row("FX-S-EUR", amount_cents=8999, currency="eur"),
        _row("FX-S-UNKNOWNCYCLE", billing_cycle=_ABSENT, amount_cents=5000),
        _row("FX-S-QUARTERLY", billing_cycle="quarterly", amount_cents=5000),
        _row("FX-S-LIVEMODE-UNKNOWN", provider_livemode=_ABSENT),
        _row("FX-S-TRIAL", status="trialing", trial_end="2030-01-01T00:00:00+00:00"),  # not within 7 days
        _row("FX-S-PASTDUE", status="past_due"),
        _row("FX-S-PASTDUE-EST", status="past_due", billing_cycle="annual", amount_cents=_ABSENT,
             recurring_discount_cents=_ABSENT, currency=_ABSENT, plan_tier_code="fx_plan_1"),
        _row("FX-S-CANCELLED", status="canceled"),
        _row("FX-S-UNPAID", status="unpaid"),
        _row("FX-S-UAT", owner_user_id="FX-U-UAT", population=_ABSENT),
        _row("FX-S-SYNTH", population="synthetic"),
        _row("FX-S-POP-UNKNOWN", population="unknown"),
        _row("FX-S-DERIVED", population=_ABSENT),
        _row("FX-S-STORE-SANDBOX", billing_cycle="six_month", amount_cents=74999, provider_livemode=_ABSENT,
             store_environment="Sandbox", billing_provider="apple", store="app_store"),
    ]


def fixture_users():
    return [
        {"id": "FX-U-CUST-OWNER", "role": "horse_owner", "email": "owner-a@fixtures.equinesync.invalid"},
        {"id": "FX-U-UAT", "role": "horse_owner", "uat_seed": True, "population": "uat",
         "email": "uat@fixtures.equinesync.invalid"},
    ]


def fixture_barns():
    return [{"id": "FX-B-1", "name": "Fixture Barn 1", "status": "active"}]


def fixture_plans():
    return [{"id": "fx_plan_1", "tier_code": "fx_plan_1", "monthly_price_cents": 4999,
             "six_month_price_cents": 24999, "annual_price_cents": 49990, "currency": "usd"}]


EXPECTED_SUMMARY = {
    "contract": rr.CONTRACT_VERSION,
    "label": LABEL,
    "subscriptions_total": 27,
    "currencies": {
        "usd": {
            "active": {"actual_cents": 75481, "actual_count": 7, "estimated_cents": 9166, "estimated_count": 2},
            "past_due": {"actual_cents": 9999, "actual_count": 1, "estimated_cents": 4166, "estimated_count": 1},
        },
        "eur": {
            "active": {"actual_cents": 8999, "actual_count": 1, "estimated_cents": 0, "estimated_count": 0},
            "past_due": {"actual_cents": 0, "actual_count": 0, "estimated_cents": 0, "estimated_count": 0},
        },
    },
    "zero": {"active": 2, "past_due": 0},
    "unknown": {"active": 6, "past_due": 0,
                "reasons": {"discount_unknown": 1, "plan_unknown": 1, "currency_missing": 1, "cycle_missing": 1,
                            "cycle_unrecognised": 1, "livemode_unknown": 1}},
    "excluded": {"trialing": 1, "cancelled": 1, "other_status": {"unpaid": 1}, "sandbox": 1, "test_mode": 0,
                 "population": {"uat": 1, "synthetic": 1}},
    "population": {"included_classified": 23, "included_derived": 1, "excluded": 2, "unknown": 1, "not_evaluated": 0},
    "population_unknown_value": {"usd": 9999},
}

# fixture → (disposition, basis, monthly_equivalent_cents, currency, unknown_reasons)
EXPECTED_ROWS = {
    "FX-S-MONTHLY": ("counted", "actual", 9999, "usd", []),
    "FX-S-SIX": ("counted", "actual", 12500, "usd", []),
    "FX-S-ANNUAL": ("counted", "actual", 12492, "usd", []),
    "FX-S-HALF": ("counted", "actual", 12499, "usd", []),
    "FX-S-DISCOUNT": ("counted", "actual", 7999, "usd", []),
    "FX-S-DISC-ANNUAL": ("counted", "actual", 9993, "usd", []),
    "FX-S-DISC-UNKNOWN": ("counted", "unknown", None, "usd", ["discount_unknown"]),
    "FX-S-ZERO": ("counted", "zero", 0, None, []),
    "FX-S-ZERO-PLAN": ("counted", "zero", 0, "usd", []),
    "FX-S-NOAMOUNT": ("counted", "catalog_estimate", 4999, "usd", []),
    "FX-S-NOAMOUNT-SIX": ("counted", "catalog_estimate", 4167, "usd", []),
    "FX-S-NOAMOUNT-NOPLAN": ("counted", "unknown", None, None, ["plan_unknown"]),
    "FX-S-NOCURRENCY": ("counted", "unknown", None, None, ["currency_missing"]),
    "FX-S-EUR": ("counted", "actual", 8999, "eur", []),
    "FX-S-UNKNOWNCYCLE": ("counted", "unknown", None, "usd", ["cycle_missing"]),
    "FX-S-QUARTERLY": ("counted", "unknown", None, "usd", ["cycle_unrecognised"]),
    "FX-S-LIVEMODE-UNKNOWN": ("counted", "unknown", None, "usd", ["livemode_unknown"]),
    "FX-S-TRIAL": ("excluded_trialing", "actual", 9999, "usd", []),
    "FX-S-PASTDUE": ("counted", "actual", 9999, "usd", []),
    "FX-S-PASTDUE-EST": ("counted", "catalog_estimate", 4166, "usd", []),
    "FX-S-CANCELLED": ("excluded_cancelled", "actual", 9999, "usd", []),
    "FX-S-UNPAID": ("excluded_status", "actual", 9999, "usd", []),
    "FX-S-UAT": ("excluded_population", "actual", 9999, "usd", []),
    "FX-S-SYNTH": ("excluded_population", "actual", 9999, "usd", []),
    "FX-S-POP-UNKNOWN": ("unknown_population", "actual", 9999, "usd", []),
    "FX-S-DERIVED": ("counted", "actual", 9999, "usd", []),
    "FX-S-STORE-SANDBOX": ("excluded_sandbox", "actual", 12500, "usd", []),
}


def _db() -> _RichDB:
    db = _RichDB()
    db.users.rows += [dict(PLATFORM)] + fixture_users()
    db.barns.rows += fixture_barns()
    db.plans.rows += fixture_plans()
    db.subscriptions.rows += fixture_subscriptions()
    return db


def _portal_client(db) -> TestClient:
    async def get_current_user():
        return dict(PLATFORM)
    app = FastAPI()
    app.include_router(build_portal_router(db=db, get_current_user=get_current_user), prefix="/api")
    return TestClient(app)


def _billing_client(db) -> TestClient:
    async def get_current_user():
        return dict(PLATFORM)
    app = FastAPI()
    app.include_router(admin_billing.build_router(db=db, get_current_user=get_current_user), prefix="/api")
    return TestClient(app)


@pytest.fixture(autouse=True)
def _quiet_audit_and_cache(monkeypatch):
    async def record(**kwargs):
        return None
    monkeypatch.setattr("core.audit.record", record)
    monkeypatch.setattr(dashboard_mod, "_KPI_CACHE", {"ts": 0.0, "data": None})
    yield


def _classified_rows():
    summary, rows = asyncio.run(rr.compute_recurring_revenue(_db()))
    by_fx = {}
    for s, r in zip(fixture_subscriptions(), rows):
        by_fx[s["fixture_id"]] = r
    return summary, by_fx


# ---------------------------------------------------------------------------
# RR-1 … RR-27: per-fixture verdicts; RR-T: the totals
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("fx", sorted(EXPECTED_ROWS))
def test_rr_per_fixture_verdict(fx):
    _summary, by_fx = _classified_rows()
    disposition, basis, cents, currency, reasons = EXPECTED_ROWS[fx]
    row = by_fx[fx]
    assert (row["disposition"], row["basis"], row["monthly_equivalent_cents"], row["currency"],
            sorted(row["unknown_reasons"])) == (disposition, basis, cents, currency, sorted(reasons)), row


def test_rr_t_summary_equals_independent_totals():
    summary, _ = _classified_rows()
    assert summary == EXPECTED_SUMMARY
    assert rr.headline_cents(summary) == 75481
    assert rr.headline_cents(summary, bucket="past_due") == 9999
    # The superseded rules each give a different number; none of them is returned.
    assert rr.headline_cents(summary) not in (84647, 75480, 85480)


def test_rr_population_coverage_cases():
    _summary, by_fx = _classified_rows()
    assert by_fx["FX-S-DERIVED"]["population"] == {"state": "included", "basis": "derived", "kind": "customer"}
    assert by_fx["FX-S-UAT"]["population"] == {"state": "excluded", "basis": "classified", "kind": "uat"}
    assert by_fx["FX-S-POP-UNKNOWN"]["population"] == {"state": "unknown", "basis": "classified", "kind": "unknown"}
    assert by_fx["FX-S-MONTHLY"]["population"] == {"state": "included", "basis": "classified", "kind": "customer"}


def test_rr_derive_population_rules():
    d = rr.derive_population
    assert d({}, {"id": "u"}, {"id": "b"})["basis"] == "derived"
    assert d({"population": "customer"}) == {"state": "included", "basis": "classified", "kind": "customer"}
    # An explicit customer that conflicts with a marker is unknown, never included (D-01c).
    assert d({"population": "customer", "fixture_provenance": "apg_synthetic"}) == {
        "state": "unknown", "basis": "conflict", "kind": "synthetic"}
    assert d({}, {"uat_seed": True}) == {"state": "excluded", "basis": "marker", "kind": "uat"}
    assert d({}, {"signup_source": "phase_admin_8_seed"}) == {"state": "excluded", "basis": "marker",
                                                              "kind": "internal_staff"}
    assert d({}, None, {"demo_seed": True}) == {"state": "excluded", "basis": "marker", "kind": "demo"}
    # A platform role alone neither excludes nor includes: review.
    assert d({}, {"platform_role": "super_admin"}) == {"state": "unknown", "basis": "platform_role",
                                                        "kind": "platform_role"}
    assert d({"population": "customer"}, {"platform_role": "super_admin"})["state"] == "included"
    assert d({"population": "vip"})["state"] == "unknown"
    assert d({"population": "founder"})["state"] == "excluded"


# ---------------------------------------------------------------------------
# RR-D / RR-O / RR-S: the two surfaces
# ---------------------------------------------------------------------------

def test_rr_d_portal_kpi_returns_headline_and_summary():
    body = _portal_client(_db()).get("/api/admin/portal/kpis").json()
    assert body["_partial"] is False and body["_coverage"] == {"observed": 11, "expected": 11}
    assert body["mrr_cents"] == 75481
    assert body["recurring_revenue"] == EXPECTED_SUMMARY
    assert body["recurring_revenue"]["label"] == LABEL
    assert "net recurring value" in body["mrr_definition"]
    # Status counts are unchanged by the contract.
    assert body["subs_active"] == 22 and body["subs_trialing"] == 1 and body["subs_past_due"] == 2


def test_rr_o_billing_overview_returns_the_same_summary():
    db = _db()
    overview = _billing_client(db).get("/api/admin/billing/overview")
    assert overview.status_code == 200, overview.text
    body = overview.json()
    assert body["mrr"]["active_monthly_cents"] == 75481
    assert body["mrr"]["past_due_monthly_cents"] == 9999
    assert body["mrr"]["currency"] == "usd" and body["mrr"]["label"] == LABEL
    assert "committed_monthly_cents" not in body["mrr"], "the superseded trial-inclusive number is gone"
    assert body["recurring_revenue"] == EXPECTED_SUMMARY
    kpi = _portal_client(db).get("/api/admin/portal/kpis").json()
    assert kpi["recurring_revenue"] == body["recurring_revenue"], "both surfaces agree"
    assert kpi["mrr_cents"] == body["mrr"]["active_monthly_cents"]
    assert body["totals"]["by_status"]["active"] == 22 and body["trials_ending_7d"] == 0


def test_rr_s_subscription_projection_carries_the_verdict():
    plans = {p["tier_code"]: p for p in fixture_plans()}
    subs = {s["fixture_id"]: s for s in fixture_subscriptions()}
    pub = admin_billing._public_sub(subs["FX-S-NOAMOUNT-SIX"], plans_by_tier=plans)
    assert pub["monthly_equivalent_cents"] == 4167
    assert pub["recurring"]["basis"] == "catalog_estimate" and pub["recurring"]["currency"] == "usd"
    pub = admin_billing._public_sub(subs["FX-S-DISC-UNKNOWN"], plans_by_tier=plans)
    assert pub["monthly_equivalent_cents"] is None
    assert pub["recurring"] == {"basis": "unknown", "currency": "usd", "unknown_reasons": ["discount_unknown"],
                                "contract": rr.CONTRACT_VERSION}
    pub = admin_billing._public_sub(subs["FX-S-DISCOUNT"], plans_by_tier=plans)
    assert pub["monthly_equivalent_cents"] == 7999 and pub["recurring"]["basis"] == "actual"
    assert pub["currency"] == "usd"
    pub = admin_billing._public_sub(subs["FX-S-ZERO-PLAN"], plans_by_tier=plans)
    assert pub["monthly_equivalent_cents"] == 0 and pub["recurring"]["basis"] == "zero"


# ---------------------------------------------------------------------------
# RR-R / RR-Z / RR-U / RR-L
# ---------------------------------------------------------------------------

def test_rr_r_rounding_is_half_up_per_subscription_then_summed():
    assert rr.half_up(74991, 6) == 12499 and round(74991 / 6) == 12498
    assert rr.half_up(24999, 6) == 4167 and round(24999 / 6) == 4166
    assert rr.half_up(149900, 12) == 12492 and rr.half_up(49990, 12) == 4166
    a = rr.classify_subscription(_row("a", billing_cycle="six_month", amount_cents=74991))
    b = rr.classify_subscription(_row("b", billing_cycle="six_month", amount_cents=74991))
    total = rr.summarise([a, b])["currencies"]["usd"]["active"]["actual_cents"]
    assert total == 24998, "two half-cents round up individually (24998), never together (24997)"


def test_rr_z_explicit_zero_never_falls_back_and_needs_no_evidence():
    plans = {p["tier_code"]: p for p in fixture_plans()}
    row = rr.classify_subscription({"status": "active", "amount_cents": 0, "plan_tier_code": "fx_plan_1",
                                    "billing_cycle": "monthly", "provider_livemode": True}, plans)
    assert row["basis"] == "zero" and row["monthly_equivalent_cents"] == 0 and row["unknown_reasons"] == []
    none = rr.classify_subscription({"status": "active", "plan_tier_code": "fx_plan_1",
                                     "billing_cycle": "monthly", "provider_livemode": True}, plans)
    assert none["basis"] == "catalog_estimate" and none["monthly_equivalent_cents"] == 4999
    neg = rr.classify_subscription({"status": "active", "amount_cents": -1, "provider_livemode": True}, plans)
    assert neg["basis"] == "unknown" and neg["unknown_reasons"] == ["amount_invalid"]
    s = rr.summarise([row])
    assert s["zero"] == {"active": 1, "past_due": 0} and s["currencies"] == {}


class _Boom(Exception):
    pass


def _fail_find(db, coll: str) -> None:
    """The collection's synchronous ``find`` raises (the read fails outright)."""
    def find(*a, **k):
        raise _Boom(f"{coll}.find down")
    db[coll].find = find


def test_rr_u_failed_read_is_unavailable_not_zero():
    db = _db()
    _fail_find(db, "subscriptions")
    body = _portal_client(db).get("/api/admin/portal/kpis").json()
    assert body["mrr_cents"] is None and body["recurring_revenue"] is None
    assert "mrr_cents" in body["_unavailable"] and body["_partial"] is True
    assert body["subs_active"] == 22, "the count reads on the same collection still succeed"
    db = _db()
    _fail_find(db, "plans")
    body = _portal_client(db).get("/api/admin/portal/kpis").json()
    assert body["mrr_cents"] is None and "mrr_cents" in body["_unavailable"]
    db = _db()
    _fail_find(db, "users")
    body = _portal_client(db).get("/api/admin/portal/kpis").json()
    assert body["mrr_cents"] is None, "a failed owner lookup cannot silently drop population evidence"
    # The billing overview fails the whole read (no partial summary there).
    db = _db()
    _fail_find(db, "users")
    with pytest.raises(_Boom):
        _billing_client(db).get("/api/admin/billing/overview")


def test_rr_l_legacy_helper_keeps_its_pinned_answers_and_no_surface_reads_it():
    h = admin_billing._monthly_equivalent_cents
    assert h({"billing_cycle": "six_month", "amount_cents": 74999}) == 12500
    assert h({"billing_cycle": "annual", "amount_cents": 149900}) == 12492
    assert h({"billing_cycle": "quarterly", "amount_cents": 100}) == 0
    src = Path(admin_billing.__file__).read_text()
    body = src[src.index("def build_router"):]
    assert "_monthly_equivalent_cents(" not in body
    dash = Path(dashboard_mod.__file__).read_text()
    assert "compute_recurring_revenue(db)" in dash and "$ifNull" not in dash


# ---------------------------------------------------------------------------
# PR-1 … PR-11: the Stripe projection
# ---------------------------------------------------------------------------

def _stripe_obj(**over):
    obj = {"id": "sub_test_pr", "object": "subscription", "status": "active", "livemode": True,
           "items": {"data": [{"price": {"id": "price_x", "unit_amount": 149900, "currency": "usd"}}]},
           "discounts": []}
    obj.update(over)
    return obj


NOW = 1_800_000_000.0


def test_pr_1_no_discount_keys_leaves_discount_unknown():
    obj = _stripe_obj()
    del obj["discounts"]
    out = producer._recurring_money_fields(obj, now_ts=NOW)
    assert out == {"currency": "usd", "provider_livemode": True}


def test_pr_2_empty_discounts_is_an_explicit_zero():
    out = producer._recurring_money_fields(_stripe_obj(), now_ts=NOW)
    assert out == {"currency": "usd", "provider_livemode": True, "recurring_discount_cents": 0,
                   "recurring_discount_basis": "none"}


def test_pr_3_legacy_null_discount_is_an_explicit_zero():
    obj = _stripe_obj(discount=None)
    del obj["discounts"]
    assert producer._recurring_money_fields(obj, now_ts=NOW)["recurring_discount_cents"] == 0


def test_pr_4_forever_percent_coupon():
    disc = {"id": "di_1", "coupon": {"id": "c", "duration": "forever", "percent_off": 20.0}, "end": None}
    out = producer._recurring_money_fields(_stripe_obj(discounts=[disc]), now_ts=NOW)
    assert out["recurring_discount_cents"] == 29980 and out["recurring_discount_basis"] == "coupon:forever"
    disc["coupon"]["percent_off"] = 12.5  # 18737.5 → 18738 half-up
    assert producer._recurring_money_fields(_stripe_obj(discounts=[disc]), now_ts=NOW)["recurring_discount_cents"] == 18738


def test_pr_5_repeating_amount_off_until_it_ends():
    disc = {"id": "di_1", "coupon": {"id": "c", "duration": "repeating", "duration_in_months": 3,
                                     "amount_off": 2000, "currency": "usd"}, "end": NOW + 100}
    out = producer._recurring_money_fields(_stripe_obj(discounts=[disc]), now_ts=NOW)
    assert out["recurring_discount_cents"] == 2000 and out["recurring_discount_basis"] == "coupon:repeating"
    disc["end"] = NOW - 1
    out = producer._recurring_money_fields(_stripe_obj(discounts=[disc]), now_ts=NOW)
    assert out["recurring_discount_cents"] == 0 and out["recurring_discount_basis"] == "coupon:repeating:not_recurring"


def test_pr_6_once_coupon_is_not_recurring():
    disc = {"id": "di_1", "coupon": {"id": "c", "duration": "once", "percent_off": 50}, "end": None}
    out = producer._recurring_money_fields(_stripe_obj(discounts=[disc]), now_ts=NOW)
    assert out["recurring_discount_cents"] == 0 and out["recurring_discount_basis"] == "coupon:once:not_recurring"


def test_pr_7_unexpanded_ids_are_unknown():
    out = producer._recurring_money_fields(_stripe_obj(discounts=["di_1"]), now_ts=NOW)
    assert out["recurring_discount_cents"] is None and out["recurring_discount_basis"] == "unknown:unexpanded"
    disc = {"id": "di_1", "coupon": "coupon_id_only", "end": None}
    out = producer._recurring_money_fields(_stripe_obj(discounts=[disc]), now_ts=NOW)
    assert out["recurring_discount_cents"] is None and out["recurring_discount_basis"] == "unknown:coupon_unexpanded"


def test_pr_8_stacked_discounts_are_unknown():
    d1 = {"id": "di_1", "coupon": {"duration": "forever", "percent_off": 10}, "end": None}
    d2 = {"id": "di_2", "coupon": {"duration": "forever", "percent_off": 10}, "end": None}
    out = producer._recurring_money_fields(_stripe_obj(discounts=[d1, d2]), now_ts=NOW)
    assert out["recurring_discount_cents"] is None and out["recurring_discount_basis"] == "unknown:stacked"


def test_pr_9_amount_off_in_another_currency_is_unknown():
    disc = {"id": "di_1", "coupon": {"duration": "forever", "amount_off": 500, "currency": "eur"}, "end": None}
    out = producer._recurring_money_fields(_stripe_obj(discounts=[disc]), now_ts=NOW)
    assert out["recurring_discount_cents"] is None and out["recurring_discount_basis"] == "unknown:amount_off_currency"


def test_pr_10_legacy_object_resolves_a_matching_id():
    legacy = {"id": "di_1", "coupon": {"duration": "forever", "percent_off": 20}, "end": None}
    out = producer._recurring_money_fields(_stripe_obj(discounts=["di_1"], discount=legacy), now_ts=NOW)
    assert out["recurring_discount_cents"] == 29980
    out = producer._recurring_money_fields(_stripe_obj(discounts=["di_other"], discount=legacy), now_ts=NOW)
    assert out["recurring_discount_cents"] is None


def test_pr_11_live_mode_and_currency_only_when_established():
    out = producer._recurring_money_fields(_stripe_obj(livemode=False), now_ts=NOW)
    assert out["provider_livemode"] is False
    obj = _stripe_obj()
    del obj["livemode"]
    obj["items"]["data"][0]["price"].pop("currency")
    out = producer._recurring_money_fields(obj, now_ts=NOW)
    assert "provider_livemode" not in out and "currency" not in out
    assert out["recurring_discount_cents"] == 0
    # A percent coupon with no gross amount cannot be valued.
    obj = _stripe_obj(discounts=[{"id": "d", "coupon": {"duration": "forever", "percent_off": 20}, "end": None}])
    obj["items"]["data"][0]["price"].pop("unit_amount")
    assert producer._recurring_money_fields(obj, now_ts=NOW)["recurring_discount_basis"] == "unknown:gross_missing"


def test_pr_h_subscription_updated_writes_the_fields_on_the_row(monkeypatch):
    async def _noop(*a, **k):
        return {}
    monkeypatch.setattr(producer, "sync_account_subscription_by_id", _noop)
    monkeypatch.setattr(producer, "sync_dunning_state", _noop)
    db = _RichDB()
    db.subscriptions.rows.append({"id": "sub_test_h", "stripe_subscription_id": "sub_test_h", "barn_id": "b1",
                                  "plan_tier_code": "starter_barn", "status": "active", "billing_cycle": "monthly",
                                  "stripe_price_id": "price_x", "amount_cents": 6999})
    disc = {"id": "di_1", "coupon": {"duration": "forever", "percent_off": 10}, "end": None}
    obj = _stripe_obj(id="sub_test_h", discounts=[disc], livemode=False, status="active")
    obj["items"]["data"][0]["price"]["unit_amount"] = 6999
    asyncio.run(producer._h_subscription_updated(db, {"type": "customer.subscription.updated",
                                                      "data": {"object": obj}}))
    row = db.subscriptions.rows[0]
    assert row["currency"] == "usd" and row["provider_livemode"] is False
    assert row["recurring_discount_cents"] == 700 and row["recurring_discount_basis"] == "coupon:forever"
    verdict = rr.classify_subscription(row)
    assert verdict["disposition"] == "excluded_test_mode", "a test-mode row is excluded, not counted"
    # The same row re-projected live and without a discount: 6999 actual.
    obj2 = _stripe_obj(id="sub_test_h", discounts=[], livemode=True)
    obj2["items"]["data"][0]["price"]["unit_amount"] = 6999
    asyncio.run(producer._h_subscription_updated(db, {"type": "customer.subscription.updated",
                                                      "data": {"object": obj2}}))
    row = db.subscriptions.rows[0]
    assert row["recurring_discount_cents"] == 0 and row["provider_livemode"] is True
    verdict = rr.classify_subscription(row)
    assert verdict["basis"] == "actual" and verdict["monthly_equivalent_cents"] == 6999
    # An unexpanded discount on a later event makes the field null (unknown), not stale.
    obj3 = _stripe_obj(id="sub_test_h", discounts=["di_9"], livemode=True)
    asyncio.run(producer._h_subscription_updated(db, {"type": "customer.subscription.updated",
                                                      "data": {"object": obj3}}))
    row = db.subscriptions.rows[0]
    assert row["recurring_discount_cents"] is None
    assert rr.classify_subscription(row)["unknown_reasons"] == ["discount_unknown"]


# ---------------------------------------------------------------------------
# EX-1 … EX-4: the real-database harness (exclusion only)
# ---------------------------------------------------------------------------

def _harness_db_name() -> str:
    return f"equinesync_test_p01f_{uuid.uuid4().hex[:8]}"


def harness_guard(db_name: str, app_env: str) -> None:
    """Refuses before any write unless this is a test database (EX-3)."""
    if app_env != "test" or not db_name.startswith("equinesync_test"):
        raise RuntimeError(f"recurring-revenue harness refuses {db_name!r} under APP_ENV={app_env!r}")


def test_ex_3_harness_refuses_a_non_test_database():
    with pytest.raises(RuntimeError):
        harness_guard("equinesync_local", "test")
    with pytest.raises(RuntimeError):
        harness_guard("equinesync_test_p01f_x", "production")
    harness_guard("equinesync_test_p01f_x", "test")


@pytest.fixture
def harness_name(_require_mongo):
    """A fresh isolated database name, guarded (EX-3), dropped after the test."""
    name = _harness_db_name()
    harness_guard(name, os.environ.get("APP_ENV", "test"))
    return name


def _provenance(rows):
    out = []
    for r in rows:
        r = copy.deepcopy(r)
        r.pop("_id", None)
        r["fixture_provenance"] = "apg_synthetic"
        r["created_by_seed"] = "apg_fixtures"
        out.append(r)
    return out


async def _in_harness(name, subs, users, barns, plans):
    """Create the database, seed, assert the precondition, run the production
    calculation unchanged, drop the database. One event loop end to end."""
    from motor.motor_asyncio import AsyncIOMotorClient
    client = AsyncIOMotorClient(os.environ["MONGO_URL"], serverSelectionTimeoutMS=5000)
    db = client[name]
    try:
        for coll, rows in (("subscriptions", subs), ("users", users), ("barns", barns), ("plans", plans)):
            if rows:
                await db[coll].insert_many(copy.deepcopy(rows))
        for coll in ("subscriptions", "users", "barns", "plans"):
            n = await db[coll].count_documents({"fixture_provenance": {"$exists": False}})
            assert n == 0, f"{coll}: {n} row(s) without fixture_provenance; the harness refuses"
            n = await db[coll].count_documents({"fixture_provenance": None})
            assert n == 0, f"{coll}: {n} row(s) with a null fixture_provenance; the harness refuses"
        return await rr.compute_recurring_revenue(db)
    finally:
        await client.drop_database(name)
        client.close()


def test_ex_1_provenance_rows_contribute_zero_everywhere(harness_name):
    subs = _provenance(fixture_subscriptions())
    for s in subs:
        s["population"] = "synthetic"
    summary, rows = asyncio.run(_in_harness(
        harness_name, subs, _provenance(fixture_users()), _provenance(fixture_barns()), _provenance(fixture_plans())))
    assert summary["currencies"] == {} and summary["zero"] == {"active": 0, "past_due": 0}
    assert summary["unknown"] == {"active": 0, "past_due": 0, "reasons": {}}
    # Status and sandbox exclusions are applied before population; the rest is synthetic.
    assert summary["excluded"] == {"trialing": 1, "cancelled": 1, "other_status": {"unpaid": 1}, "sandbox": 1,
                                   "test_mode": 0, "population": {"synthetic": 23}}
    assert summary["population"] == {"included_classified": 0, "included_derived": 0, "excluded": 27,
                                     "unknown": 0, "not_evaluated": 0}
    assert summary["population_unknown_value"] == {}
    assert rr.headline_cents(summary) == 0 and rr.headline_cents(summary, bucket="past_due") == 0


def test_ex_2_a_classified_customer_with_provenance_is_unknown_never_included(harness_name):
    subs = _provenance(fixture_subscriptions()[:1])  # FX-S-MONTHLY, population "customer" kept
    summary, rows = asyncio.run(_in_harness(
        harness_name, subs, _provenance(fixture_users()), _provenance(fixture_barns()), _provenance(fixture_plans())))
    assert rows[0]["population"] == {"state": "unknown", "basis": "conflict", "kind": "synthetic"}
    assert rows[0]["disposition"] == "unknown_population"
    assert rr.headline_cents(summary) == 0
    assert summary["population_unknown_value"] == {"usd": 9999}, "the money stays visible, outside every subtotal"


def test_ex_4_owner_markers_and_platform_roles_in_process():
    """The owner-marker and platform-role rules (in-process: a provenance
    marker on the row itself would dominate in the real-database harness)."""
    db = _RichDB()
    db.users.rows += [{"id": "u-uat", "uat_seed": True}, {"id": "u-staff", "platform_role": "support_admin"},
                      {"id": "u-demo", "demo_seed_key": "k"}]
    db.subscriptions.rows += [_row("FX-S-UAT-OWNER", owner_user_id="u-uat", population=_ABSENT),
                              _row("FX-S-STAFF-OWNER", owner_user_id="u-staff", population=_ABSENT),
                              _row("FX-S-DEMO-OWNER", owner_user_id="u-demo", population=_ABSENT)]
    summary, rows = asyncio.run(rr.compute_recurring_revenue(db))
    assert rows[0]["population"] == {"state": "excluded", "basis": "marker", "kind": "uat"}
    assert rows[1]["population"] == {"state": "unknown", "basis": "platform_role", "kind": "platform_role"}
    assert rows[2]["population"] == {"state": "excluded", "basis": "marker", "kind": "demo"}
    assert summary["excluded"]["population"] == {"uat": 1, "demo": 1} and summary["population"]["unknown"] == 1
    assert summary["population_unknown_value"] == {"usd": 9999} and rr.headline_cents(summary) == 0

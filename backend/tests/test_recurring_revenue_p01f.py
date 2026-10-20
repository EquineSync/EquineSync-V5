"""P01-F (ADM-008): one recurring-revenue contract for both admin surfaces.

Founder decision D-06 (accepted with amendments 15 Oct 2026) and the near-term
population rule of D-01c (18 Oct 2026); Codex REWORK R-461-01..07 and advisory
N-461-01 (19 Oct 2026) applied. The fixtures and the independent expected
totals are `docs/admin_portal/APG-00_FIXTURES.md` §2; the contract is
`core/recurring_revenue.py`.

Simulated eligible customers exist only here, as in-memory rows the real route
code reads through the shared fake database; nothing is written to any
database. The real-database harness (EX-1, EX-2) proves exclusion only.

RR-1 … RR-27  per-fixture verdict (disposition, basis, value, currency, reasons)
RR-T          the summary over the 27 fixtures equals the independent totals
RR-G          population at the billing-workspace grain (R-461-01/02): no
              evidence is unknown; the purchaser is independent; a row label
              cannot include; conflicts are unknown; missing workspace unknown
RR-X          independent uncertainties survive into the summary (R-461-05)
RR-D / RR-O   the two routes return the same summary; RR-S projection
RR-R / RR-Z   rounding; explicit zero
RR-U          a failed read is unavailable (null, named), never 0
RR-N          a stored repeating discount past its recorded end no longer
              applies (N-461-01)
RR-B          the inventory is exhausted: 100,001 rows (R-461-07)
RR-L          the legacy helper's pinned answers; no surface reads it
PR-1 … PR-16  the Stripe projection: scopes, expansion, applicability,
              quantity, live mode, currency (R-461-03/04)
PR-H          subscription.updated writes the fields; PR-RS the resync path
              through the pinned client's shape and expansions
EX-1, EX-2    real-database harness; EX-3 refusal; EX-4 purchaser independence
"""
from __future__ import annotations

import asyncio
import copy
import os
import sys
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from privileged_session_support import proven_verdict  # noqa: E402  (P01-D: the verdict the auth layer attaches)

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

PLATFORM = {"id": "es-platform", "role": "admin", "platform_role": "platform_admin", "_privileged_session": proven_verdict(), "barn_id": "hq",
            "email": "p@equinesync.test", "full_name": "Platform"}
LABEL = "Provisional — derived exclusions; classification incomplete"
NOW = datetime(2026, 10, 19, 12, 0, tzinfo=timezone.utc)


# ---------------------------------------------------------------------------
# The §2 fixtures (in-memory only)
# ---------------------------------------------------------------------------

_ABSENT = object()


def _row(fx: str, **fields):
    base = {"fixture_id": fx, "id": f"sub_test_{fx}", "stripe_subscription_id": f"sub_test_{fx}",
            "owner_user_id": "FX-U-CUST-OWNER", "barn_id": "FX-B-1", "account_id": "FX-B-1",
            "status": "active", "billing_cycle": "monthly", "amount_cents": 9999, "currency": "usd",
            "recurring_discount_cents": 0, "provider_livemode": True,
            "created_at": "2026-10-01T00:00:00+00:00"}
    base.update(fields)
    for k in [k for k, v in list(base.items()) if v is _ABSENT]:
        del base[k]
    return base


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
        _row("FX-S-UAT", owner_user_id="FX-U-UAT", barn_id="FX-B-UAT", account_id="FX-B-UAT"),
        _row("FX-S-SYNTH", barn_id="FX-B-SYNTH", account_id="FX-B-SYNTH", population="synthetic",
             fixture_provenance="apg_synthetic"),
        _row("FX-S-POP-UNKNOWN", barn_id="FX-B-UNKNOWN", account_id="FX-B-UNKNOWN"),
        _row("FX-S-UNCLASSIFIED", barn_id="FX-B-NONE", account_id="FX-B-NONE"),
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
    return [
        {"id": "FX-B-1", "name": "Fixture Barn 1", "status": "active", "population": "customer"},
        {"id": "FX-B-UAT", "name": "Fixture UAT Barn", "status": "active", "uat_seed": True, "population": "uat"},
        {"id": "FX-B-SYNTH", "name": "Fixture Synthetic Barn", "status": "active", "population": "synthetic",
         "fixture_provenance": "apg_synthetic"},
        {"id": "FX-B-UNKNOWN", "name": "Fixture Unknown Barn", "status": "active", "population": "unknown"},
        {"id": "FX-B-NONE", "name": "Fixture Unclassified Barn", "status": "active"},
    ]


def fixture_plans():
    return [{"id": "fx_plan_1", "tier_code": "fx_plan_1", "monthly_price_cents": 4999,
             "six_month_price_cents": 24999, "annual_price_cents": 49990, "currency": "usd"}]


def _block(a=0, ac=0, e=0, ec=0):
    return {"actual_cents": a, "actual_count": ac, "estimated_cents": e, "estimated_count": ec}


EXPECTED_SUMMARY = {
    "contract": rr.CONTRACT_VERSION,
    "label": LABEL,
    "count_grain": rr.COUNT_GRAIN,
    "subscriptions_total": 27,
    "currencies": {
        "usd": {"active": _block(65482, 6, 9166, 2), "past_due": _block(9999, 1, 4166, 1)},
        "eur": {"active": _block(8999, 1), "past_due": _block()},
    },
    "zero": {"active": 2, "past_due": 0},
    "unknown": {"active": 8, "past_due": 0,
                "reasons": {"discount_unknown": 1, "plan_unknown": 1, "currency_missing": 1, "cycle_missing": 1,
                            "cycle_unrecognised": 1, "livemode_unknown": 1, "population_classified_unknown": 1,
                            "population_no_evidence": 1}},
    "conditional_label": rr.CONDITIONAL_LABEL,
    "conditional_value": {"usd": {"active": _block(29997, 3), "past_due": _block()}},
    "excluded": {"trialing": 1, "cancelled": 1, "other_status": {"unpaid": 1}, "sandbox": 1, "test_mode": 0,
                 "population": {"uat": 1, "synthetic": 1}},
    "population": {"included": 23, "excluded": 2, "unknown": 2, "not_evaluated": 0,
                   "unknown_reasons": {"classified_unknown": 1, "no_evidence": 1}},
    "live": {"live": 25, "excluded": 1, "unknown": 1},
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
    "FX-S-LIVEMODE-UNKNOWN": ("conditional", "actual", 9999, "usd", []),
    "FX-S-TRIAL": ("excluded_trialing", "actual", 9999, "usd", []),
    "FX-S-PASTDUE": ("counted", "actual", 9999, "usd", []),
    "FX-S-PASTDUE-EST": ("counted", "catalog_estimate", 4166, "usd", []),
    "FX-S-CANCELLED": ("excluded_cancelled", "actual", 9999, "usd", []),
    "FX-S-UNPAID": ("excluded_status", "actual", 9999, "usd", []),
    "FX-S-UAT": ("excluded_population", "actual", 9999, "usd", []),
    "FX-S-SYNTH": ("excluded_population", "actual", 9999, "usd", []),
    "FX-S-POP-UNKNOWN": ("conditional", "actual", 9999, "usd", []),
    "FX-S-UNCLASSIFIED": ("conditional", "actual", 9999, "usd", []),
    "FX-S-STORE-SANDBOX": ("excluded_sandbox", "actual", 12500, "usd", []),
}
EXPECTED_POPULATION = {
    "FX-S-MONTHLY": {"state": "included", "basis": "classified", "kind": "customer"},
    "FX-S-UAT": {"state": "excluded", "basis": "classified", "kind": "uat"},
    "FX-S-SYNTH": {"state": "excluded", "basis": "classified", "kind": "synthetic"},
    "FX-S-POP-UNKNOWN": {"state": "unknown", "basis": "classified_unknown", "kind": "unknown"},
    "FX-S-UNCLASSIFIED": {"state": "unknown", "basis": "no_evidence", "kind": "unclassified"},
    "FX-S-LIVEMODE-UNKNOWN": {"state": "included", "basis": "classified", "kind": "customer"},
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
    summary, rows = asyncio.run(rr.compute_recurring_revenue(_db(), now=NOW))
    by_fx = {s["fixture_id"]: r for s, r in zip(fixture_subscriptions(), rows)}
    return summary, by_fx


# ---------------------------------------------------------------------------
# RR-1 … RR-27, RR-T
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("fx", sorted(EXPECTED_ROWS))
def test_rr_per_fixture_verdict(fx):
    _summary, by_fx = _classified_rows()
    disposition, basis, cents, currency, reasons = EXPECTED_ROWS[fx]
    row = by_fx[fx]
    assert (row["disposition"], row["basis"], row["monthly_equivalent_cents"], row["currency"],
            sorted(row["unknown_reasons"])) == (disposition, basis, cents, currency, sorted(reasons)), row
    if fx in EXPECTED_POPULATION:
        assert row["population"] == EXPECTED_POPULATION[fx]


def test_rr_t_summary_equals_independent_totals():
    summary, _ = _classified_rows()
    assert summary == EXPECTED_SUMMARY
    assert rr.headline_cents(summary) == 65482
    assert rr.headline_cents(summary, bucket="past_due") == 9999
    # The superseded rules each give a different number; none of them is returned.
    assert rr.headline_cents(summary) not in (75481, 74647, 65480, 75480, 95478)


def test_rr_live_and_population_facts_are_reported_per_row():
    _summary, by_fx = _classified_rows()
    assert by_fx["FX-S-LIVEMODE-UNKNOWN"]["live"] == {"state": "unknown", "reason": "livemode_unknown"}
    assert by_fx["FX-S-STORE-SANDBOX"]["live"] == {"state": "excluded", "reason": "sandbox"}
    assert by_fx["FX-S-MONTHLY"]["live"] == {"state": "live", "reason": None}
    assert by_fx["FX-S-UNCLASSIFIED"]["basis"] == "actual", "value is established even when population is not"


# ---------------------------------------------------------------------------
# RR-G: population at the workspace grain (R-461-01 / R-461-02)
# ---------------------------------------------------------------------------

CUSTOMER_WS = {"id": "ws", "population": "customer"}
FOUNDER_WS = {"id": "ws", "population": "founder"}
NO_WS = {"id": "ws"}


def test_rr_g_no_evidence_is_unknown_never_customer():
    d = rr.derive_population
    assert d({}, NO_WS) == {"state": "unknown", "basis": "no_evidence", "kind": "unclassified"}
    assert d({}, None) == {"state": "unknown", "basis": "workspace_missing", "kind": "unresolved"}
    # A normal live payment with no verified business classification stays outside the subtotal.
    summary, rows = asyncio.run(rr.compute_recurring_revenue(_db_with(
        subs=[_row("A", barn_id="ws", account_id="ws")], barns=[NO_WS]), now=NOW))
    assert rows[0]["disposition"] == "conditional" and rows[0]["basis"] == "actual"
    assert rr.headline_cents(summary) == 0
    assert summary["conditional_value"] == {"usd": {"active": _block(9999, 1), "past_due": _block()}}
    assert summary["unknown"] == {"active": 1, "past_due": 0, "reasons": {"population_no_evidence": 1}}
    assert summary["population"]["unknown"] == 1 and summary["population"]["unknown_reasons"] == {"no_evidence": 1}


def test_rr_g_purchaser_and_row_label_never_decide_the_business():
    d = rr.derive_population
    # A Founder-classified person administering a customer-classified workspace: counted.
    assert d({"owner_user_id": "founder"}, CUSTOMER_WS)["state"] == "included"
    # A customer-labelled row or purchaser over a Founder-classified workspace: excluded.
    assert d({"population": "customer"}, FOUNDER_WS) == {"state": "excluded", "basis": "classified", "kind": "founder"}
    # A row label alone establishes nothing.
    assert d({"population": "customer"}, NO_WS) == {"state": "unknown", "basis": "row_label_only", "kind": "unresolved"}
    # Conflicts are unknown: a synthetic row label or marker against a customer workspace.
    assert d({"population": "synthetic"}, CUSTOMER_WS) == {"state": "unknown", "basis": "conflict", "kind": "synthetic"}
    assert d({"fixture_provenance": "apg_synthetic"}, CUSTOMER_WS) == {"state": "unknown", "basis": "conflict",
                                                                       "kind": "synthetic"}
    assert d({}, {"id": "ws", "population": "customer", "uat_seed": True}) == {"state": "unknown", "basis": "conflict",
                                                                                "kind": "uat"}
    # Markers and excluding labels exclude; an unknown or unrecognised classification is unknown.
    assert d({}, {"id": "ws", "demo_seed": True}) == {"state": "excluded", "basis": "marker", "kind": "demo"}
    assert d({"uat_seed": True}, NO_WS) == {"state": "excluded", "basis": "marker", "kind": "uat"}
    assert d({"population": "synthetic"}, NO_WS) == {"state": "excluded", "basis": "row_classified", "kind": "synthetic"}
    assert d({}, {"id": "ws", "population": "unknown"})["basis"] == "classified_unknown"
    assert d({}, {"id": "ws", "population": "vip"})["basis"] == "unrecognised"
    assert d({}, {"id": "ws", "signup_source": "phase_admin_8_seed"}) == {"state": "excluded", "basis": "marker",
                                                                          "kind": "internal_staff"}


def _db_with(*, subs, barns, plans=None, users=None):
    db = _RichDB()
    db.users.rows += [dict(PLATFORM)] + list(users or [])
    db.barns.rows += list(barns)
    db.plans.rows += list(plans or fixture_plans())
    db.subscriptions.rows += list(subs)
    return db


def test_rr_g_three_directions_through_the_loader():
    """Codex probes: person vs workspace vs row label, end to end."""
    db = _db_with(
        subs=[_row("A", owner_user_id="founder-person", barn_id="cust", account_id="cust"),
              _row("B", population="customer", barn_id="founder-ws", account_id="founder-ws"),
              _row("C", owner_user_id="customer-person", barn_id="founder-ws", account_id="founder-ws")],
        barns=[{"id": "cust", "population": "customer"}, {"id": "founder-ws", "population": "founder"}],
        users=[{"id": "founder-person", "population": "founder", "platform_role": "super_admin", "_privileged_session": proven_verdict()},
               {"id": "customer-person", "population": "customer"}])
    summary, rows = asyncio.run(rr.compute_recurring_revenue(db, now=NOW))
    assert rows[0]["disposition"] == "counted", "the Founder administering a customer barn does not exclude it"
    assert rows[1]["disposition"] == "excluded_population" and rows[1]["population"]["kind"] == "founder"
    assert rows[2]["disposition"] == "excluded_population" and rows[2]["population"]["kind"] == "founder"
    assert rr.headline_cents(summary) == 9999 and summary["excluded"]["population"] == {"founder": 2}


# ---------------------------------------------------------------------------
# RR-X: independent uncertainties (R-461-05)
# ---------------------------------------------------------------------------

def test_rr_c_counts_are_per_subscription_row_and_span_all_currencies():
    """R-461-D03: one workspace with two subscriptions counts twice in population
    coverage; zero and unknown counts include non-USD and currency-less rows."""
    db = _db_with(subs=[_row("A"), _row("B", amount_cents=0, currency="eur", recurring_discount_cents=_ABSENT),
                        _row("C", currency="eur", recurring_discount_cents=_ABSENT), _row("D", currency=_ABSENT)],
                  barns=[{"id": "FX-B-1", "population": "customer"}])
    summary, rows = asyncio.run(rr.compute_recurring_revenue(db, now=NOW))
    assert summary["count_grain"] == rr.COUNT_GRAIN
    assert summary["population"]["included"] == 4, "subscription rows, not workspaces (one workspace here)"
    assert summary["zero"] == {"active": 1, "past_due": 0}, "the EUR zero counts although no USD row is zero"
    assert summary["unknown"] == {"active": 2, "past_due": 0, "reasons": {"discount_unknown": 1, "currency_missing": 1}}
    assert summary["currencies"]["usd"]["active"]["actual_count"] == 1 and "eur" not in summary["currencies"]


def test_rr_x_unknown_population_does_not_hide_other_unknowns_or_merge_buckets():
    unknown_ws = {"id": "u", "population": "unknown"}
    db = _db_with(
        subs=[_row("active-actual", amount_cents=9000, barn_id="u", account_id="u"),
              _row("pastdue-actual", status="past_due", amount_cents=5000, barn_id="u", account_id="u"),
              _row("active-estimate", amount_cents=_ABSENT, recurring_discount_cents=_ABSENT, currency=_ABSENT,
                   plan_tier_code="fx_plan_1", barn_id="u", account_id="u"),
              _row("active-no-livemode", amount_cents=3000, provider_livemode=_ABSENT, barn_id="u", account_id="u"),
              _row("active-no-value", amount_cents=_ABSENT, recurring_discount_cents=_ABSENT, currency=_ABSENT,
                   barn_id="u", account_id="u")],
        barns=[unknown_ws])
    summary, rows = asyncio.run(rr.compute_recurring_revenue(db, now=NOW))
    assert all(r["disposition"] == "conditional" for r in rows)
    assert summary["currencies"] == {} and rr.headline_cents(summary) == 0
    assert summary["conditional_value"] == {"usd": {"active": _block(12000, 2, 4999, 1), "past_due": _block(5000, 1)}}
    assert summary["unknown"] == {"active": 4, "past_due": 1,
                                  "reasons": {"population_classified_unknown": 5, "livemode_unknown": 1,
                                              "plan_missing": 1}}
    assert summary["live"] == {"live": 4, "excluded": 0, "unknown": 1}
    assert rows[4]["basis"] == "unknown" and rows[4]["unknown_reasons"] == ["plan_missing"]


# ---------------------------------------------------------------------------
# RR-D / RR-O / RR-S
# ---------------------------------------------------------------------------

def test_rr_d_portal_kpi_returns_headline_and_summary():
    body = _portal_client(_db()).get("/api/admin/portal/kpis").json()
    assert body["_partial"] is False and body["_coverage"] == {"observed": 11, "expected": 11}
    assert body["mrr_cents"] == 65482
    rrv = body["recurring_revenue"]
    assert {k: v for k, v in rrv.items() if k != "contract"} == {k: v for k, v in EXPECTED_SUMMARY.items() if k != "contract"}
    assert rrv["label"] == LABEL
    assert "net recurring value" in body["mrr_definition"]
    assert body["subs_active"] == 22 and body["subs_trialing"] == 1 and body["subs_past_due"] == 2


def test_rr_o_billing_overview_returns_the_same_summary():
    db = _db()
    overview = _billing_client(db).get("/api/admin/billing/overview")
    assert overview.status_code == 200, overview.text
    body = overview.json()
    assert body["mrr"]["active_monthly_cents"] == 65482
    assert body["mrr"]["past_due_monthly_cents"] == 9999
    assert body["mrr"]["currency"] == "usd" and body["mrr"]["label"] == LABEL
    assert "committed_monthly_cents" not in body["mrr"], "the superseded trial-inclusive number is gone"
    kpi = _portal_client(db).get("/api/admin/portal/kpis").json()
    assert kpi["recurring_revenue"] == body["recurring_revenue"], "both surfaces agree"
    assert kpi["mrr_cents"] == body["mrr"]["active_monthly_cents"]
    assert body["recurring_revenue"]["conditional_value"] == EXPECTED_SUMMARY["conditional_value"]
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
    pub = admin_billing._public_sub(subs["FX-S-ZERO-PLAN"], plans_by_tier=plans)
    assert pub["monthly_equivalent_cents"] == 0 and pub["recurring"]["basis"] == "zero"


# ---------------------------------------------------------------------------
# RR-R / RR-Z / RR-U / RR-N / RR-B / RR-L
# ---------------------------------------------------------------------------

def test_rr_r_rounding_is_half_up_per_subscription_then_summed():
    assert rr.half_up(74991, 6) == 12499 and round(74991 / 6) == 12498
    assert rr.half_up(24999, 6) == 4167 and round(24999 / 6) == 4166
    assert rr.half_up(149900, 12) == 12492 and rr.half_up(49990, 12) == 4166
    pop = {"state": "included", "basis": "classified", "kind": "customer"}
    a = rr.classify_subscription(_row("a", billing_cycle="six_month", amount_cents=74991), population=pop)
    b = rr.classify_subscription(_row("b", billing_cycle="six_month", amount_cents=74991), population=pop)
    total = rr.summarise([a, b])["currencies"]["usd"]["active"]["actual_cents"]
    assert total == 24998, "two half-cents round up individually (24998), never together (24997)"


def test_rr_z_explicit_zero_never_falls_back_and_needs_no_evidence():
    plans = {p["tier_code"]: p for p in fixture_plans()}
    pop = {"state": "included", "basis": "classified", "kind": "customer"}
    row = rr.classify_subscription({"status": "active", "amount_cents": 0, "plan_tier_code": "fx_plan_1",
                                    "billing_cycle": "monthly", "provider_livemode": True}, plans, pop)
    assert row["basis"] == "zero" and row["monthly_equivalent_cents"] == 0 and row["unknown_reasons"] == []
    none = rr.classify_subscription({"status": "active", "plan_tier_code": "fx_plan_1",
                                     "billing_cycle": "monthly", "provider_livemode": True}, plans, pop)
    assert none["basis"] == "catalog_estimate" and none["monthly_equivalent_cents"] == 4999
    neg = rr.classify_subscription({"status": "active", "amount_cents": -1, "provider_livemode": True}, plans, pop)
    assert neg["basis"] == "unknown" and neg["unknown_reasons"] == ["amount_invalid"]
    s = rr.summarise([row])
    assert s["zero"] == {"active": 1, "past_due": 0} and s["currencies"] == {}


class _Boom(Exception):
    pass


def _fail_find(db, coll: str) -> None:
    def find(*a, **k):
        raise _Boom(f"{coll}.find down")
    db[coll].find = find


def test_rr_u_failed_read_is_unavailable_not_zero():
    for coll in ("subscriptions", "plans", "barns"):
        db = _db()
        _fail_find(db, coll)
        body = _portal_client(db).get("/api/admin/portal/kpis").json()
        assert body["mrr_cents"] is None and body["recurring_revenue"] is None, coll
        assert "mrr_cents" in body["_unavailable"] and body["_partial"] is True
    db = _db()
    _fail_find(db, "subscriptions")
    body = _portal_client(db).get("/api/admin/portal/kpis").json()
    assert body["subs_active"] == 22, "the count reads on the same collection still succeed"
    db = _db()
    _fail_find(db, "barns")
    with pytest.raises(_Boom):
        _billing_client(db).get("/api/admin/billing/overview")


def test_rr_n_a_stored_repeating_discount_past_its_end_no_longer_applies():
    pop = {"state": "included", "basis": "classified", "kind": "customer"}
    live = _row("a", recurring_discount_cents=2000, recurring_discount_end=(NOW + timedelta(days=5)).isoformat())
    gone = _row("b", recurring_discount_cents=2000, recurring_discount_end=(NOW - timedelta(days=1)).isoformat())
    assert rr.classify_subscription(live, population=pop, now=NOW)["monthly_equivalent_cents"] == 7999
    assert rr.classify_subscription(gone, population=pop, now=NOW)["monthly_equivalent_cents"] == 9999
    epoch = _row("c", recurring_discount_cents=2000, recurring_discount_end=int((NOW - timedelta(days=1)).timestamp()))
    assert rr.classify_subscription(epoch, population=pop, now=NOW)["monthly_equivalent_cents"] == 9999
    forever = _row("d", recurring_discount_cents=2000, recurring_discount_end=None)
    assert rr.classify_subscription(forever, population=pop, now=NOW)["monthly_equivalent_cents"] == 7999


def test_rr_b_the_inventory_is_exhausted_not_capped():
    n = 100_001
    db = _db_with(subs=[_row(f"r{i}", id=f"sub_r{i}", stripe_subscription_id=f"sub_r{i}") for i in range(n)],
                  barns=[{"id": "FX-B-1", "population": "customer"}])
    summary, rows = asyncio.run(rr.compute_recurring_revenue(db, now=NOW))
    assert summary["subscriptions_total"] == n and len(rows) == n
    assert rr.headline_cents(summary) == n * 9999
    assert summary["currencies"]["usd"]["active"]["actual_count"] == n
    # The billing overview's own scan goes through the same exhaustive loader.
    src = Path(admin_billing.__file__).read_text()
    assert "load_subscriptions(db)" in src and "to_list(length=100_000)" not in src[src.index("async def overview"):src.index("# B. Subscriptions table")]
    core = Path(rr.__file__).read_text()
    assert "to_list(" not in core, "no capped page reads in the contract"


def test_rr_l_legacy_helper_keeps_its_pinned_answers_and_no_surface_reads_it():
    h = admin_billing._monthly_equivalent_cents
    assert h({"billing_cycle": "six_month", "amount_cents": 74999}) == 12500
    assert h({"billing_cycle": "annual", "amount_cents": 149900}) == 12492
    assert h({"billing_cycle": "quarterly", "amount_cents": 100}) == 0
    src = Path(admin_billing.__file__).read_text()
    assert "_monthly_equivalent_cents(" not in src[src.index("def build_router"):]
    dash = Path(dashboard_mod.__file__).read_text()
    assert "compute_recurring_revenue(db)" in dash and "$ifNull" not in dash


# ---------------------------------------------------------------------------
# PR-1 … PR-16: the Stripe projection (R-461-03 / R-461-04)
# ---------------------------------------------------------------------------

NOW_TS = NOW.timestamp()


def _real_future_end() -> int:
    """A coupon end one day after the REAL clock: the resync producer reads the
    live clock (no now_ts), so an end pinned to NOW (a calendar date) expires
    the day after it and turns a repeating discount into 0 (CI failure on
    20 Oct 2026)."""
    import time as _time
    return (int(_time.time()) // 86400) * 86400 + 2 * 86400


def _coupon(**over):
    c = {"id": "c", "object": "coupon", "duration": "forever", "percent_off": 20.0, "valid": True}
    c.update(over)
    return c


def _disc(coupon, end=None, legacy=False, **over):
    """A Discount reference: the pinned API's ``source.coupon`` shape, or the legacy flat ``coupon``."""
    d = {"id": "di_1", "object": "discount", "end": end}
    if legacy:
        d["coupon"] = coupon
    else:
        d["source"] = {"type": "coupon", "coupon": coupon}
    d.update(over)
    return d


def _obj(*, discounts=None, item_discounts=None, customer=None, quantity=1, product="prod_this",
         unit_amount=149900, extra_items=0, **over):
    """A subscription object with every discount scope observed unless a scope is passed as _ABSENT."""
    item = {"id": "si_1", "price": {"id": "price_x", "unit_amount": unit_amount, "currency": "usd", "product": product},
            "quantity": quantity}
    if item_discounts is not _ABSENT:
        item["discounts"] = [] if item_discounts is None else item_discounts
    items = [item] + [dict(item, id=f"si_{i + 2}") for i in range(extra_items)]
    obj = {"id": "sub_test_pr", "object": "subscription", "status": "active", "livemode": True,
           "items": {"object": "list", "data": items}}
    if discounts is not _ABSENT:
        obj["discounts"] = [] if discounts is None else discounts
    if customer is None:
        obj["customer"] = {"id": "cus_1", "object": "customer", "discount": None}
    elif customer is not _ABSENT:
        obj["customer"] = customer
    obj.update(over)
    return obj


def _fields(obj):
    return producer._recurring_money_fields(obj, now_ts=NOW_TS)


def test_pr_1_no_discount_keys_anywhere_says_nothing_about_discounts():
    obj = _obj(discounts=_ABSENT, item_discounts=_ABSENT, customer=_ABSENT)
    assert _fields(obj) == {"currency": "usd", "provider_livemode": True}


def test_pr_2_every_scope_observed_and_empty_is_an_explicit_zero():
    out = _fields(_obj())
    assert out == {"currency": "usd", "provider_livemode": True, "recurring_discount_cents": 0,
                   "recurring_discount_basis": "none", "recurring_discount_end": None}


def test_pr_3_an_unobserved_scope_is_unknown_not_zero():
    # The webhook shape: subscription-level list empty, customer an unexpanded id.
    out = _fields(_obj(customer="cus_1"))
    assert out["recurring_discount_cents"] is None
    assert out["recurring_discount_basis"] == "unknown:customer_discounts_unobserved"
    out = _fields(_obj(item_discounts=_ABSENT))
    assert out["recurring_discount_basis"] == "unknown:item_discounts_unobserved"
    out = _fields(_obj(discounts=_ABSENT))
    assert out["recurring_discount_basis"] == "unknown:subscription_discounts_unobserved"
    obj = _obj()
    obj["items"] = {"object": "list", "data": []}
    assert _fields(obj)["recurring_discount_basis"] == "unknown:items_unobserved"


def test_pr_4_the_pinned_api_shape_and_the_legacy_shape_both_resolve():
    out = _fields(_obj(discounts=[_disc(_coupon())]))
    assert out["recurring_discount_cents"] == 29980 and out["recurring_discount_basis"] == "coupon:forever:subscription"
    out = _fields(_obj(discounts=[_disc(_coupon(), legacy=True)]))
    assert out["recurring_discount_cents"] == 29980
    out = _fields(_obj(discounts=[_disc(_coupon(percent_off=12.5))]))
    assert out["recurring_discount_cents"] == 18738  # 18737.5 half-up
    legacy_null = _obj(discounts=_ABSENT, discount=None)
    assert _fields(legacy_null)["recurring_discount_cents"] == 0


def test_pr_5_repeating_amount_off_until_it_ends_records_the_end():
    disc = _disc(_coupon(duration="repeating", duration_in_months=3, percent_off=None, amount_off=2000, currency="usd"),
                 end=int(NOW_TS) + 100)
    out = _fields(_obj(discounts=[disc]))
    assert out["recurring_discount_cents"] == 2000 and out["recurring_discount_basis"] == "coupon:repeating:subscription"
    assert out["recurring_discount_end"] == producer._ts_to_iso(int(NOW_TS) + 100)
    disc["end"] = int(NOW_TS) - 1
    out = _fields(_obj(discounts=[disc]))
    assert out["recurring_discount_cents"] == 0 and out["recurring_discount_basis"] == "none"


def test_pr_6_once_coupon_is_not_recurring():
    out = _fields(_obj(discounts=[_disc(_coupon(duration="once", percent_off=50))]))
    assert out["recurring_discount_cents"] == 0 and out["recurring_discount_basis"] == "none"


def test_pr_7_unexpanded_references_are_unknown():
    assert _fields(_obj(discounts=["di_1"]))["recurring_discount_basis"] == "unknown:subscription_discount_unexpanded"
    assert _fields(_obj(discounts=[_disc("coupon_id")]))["recurring_discount_basis"] == "unknown:subscription_coupon_unexpanded"
    assert _fields(_obj(discounts=[{"id": "di_1", "object": "discount"}]))["recurring_discount_basis"] == "unknown:subscription_coupon_unexpanded"


def test_pr_8_stacked_applicable_coupons_are_unknown():
    out = _fields(_obj(discounts=[_disc(_coupon(percent_off=10)), _disc(_coupon(percent_off=10), id="di_2")]))
    assert out["recurring_discount_cents"] is None and out["recurring_discount_basis"] == "unknown:stacked"
    # Subscription-level and item-level discounts on the one item stack: not valued here.
    out = _fields(_obj(discounts=[_disc(_coupon(percent_off=10))],
                       item_discounts=[_disc(_coupon(percent_off=10), id="di_item")]))
    assert out["recurring_discount_basis"] == "unknown:stacked_scopes"


def test_pr_17_customer_discount_is_inherited_only_without_a_subscription_discount():
    """R-461-D02: provider precedence before applicability."""
    customer20 = {"id": "cus_1", "object": "customer", "discount": _disc(_coupon(percent_off=20), id="di_cust")}
    # Control: no subscription or item discount → the customer's applies.
    out = _fields(_obj(customer=customer20, unit_amount=10000))
    assert out["recurring_discount_cents"] == 2000 and out["recurring_discount_basis"] == "coupon:forever:customer"
    # A subscription discount overrides the customer's (10 %, not 20 % and not 30 %).
    out = _fields(_obj(discounts=[_disc(_coupon(percent_off=10))], customer=customer20, unit_amount=10000))
    assert out["recurring_discount_cents"] == 1000 and out["recurring_discount_basis"] == "coupon:forever:subscription"
    # Codex's case: a subscription coupon restricted to another product still overrides; net is the full 10,000.
    other = _coupon(applies_to={"products": ["prod_other"]})
    out = _fields(_obj(discounts=[_disc(other)], customer=customer20, unit_amount=10000))
    assert out["recurring_discount_cents"] == 0 and out["recurring_discount_basis"] == "none"
    row = {"status": "active", "billing_cycle": "monthly", "amount_cents": 10000, "provider_livemode": True, **out}
    pop = {"state": "included", "basis": "classified", "kind": "customer"}
    assert rr.classify_subscription(row, population=pop, now=NOW)["monthly_equivalent_cents"] == 10000
    # An item-level discount does not establish that the customer's is ineffective
    # (N-461-D2-01): the combination is unknown; alone, the item discount applies;
    # with the customer scope unobserved it is unknown.
    out = _fields(_obj(item_discounts=[_disc(_coupon(percent_off=10), id="di_item")], customer=customer20,
                       unit_amount=10000))
    assert out["recurring_discount_cents"] is None
    assert out["recurring_discount_basis"] == "unknown:item_and_customer_unresolved"
    out = _fields(_obj(item_discounts=[_disc(_coupon(percent_off=10), id="di_item")], unit_amount=10000))
    assert out["recurring_discount_cents"] == 1000 and out["recurring_discount_basis"] == "coupon:forever:item"
    out = _fields(_obj(item_discounts=[_disc(_coupon(percent_off=10), id="di_item")], customer="cus_1",
                       unit_amount=10000))
    assert out["recurring_discount_basis"] == "unknown:customer_discounts_unobserved"
    # With a subscription discount present the customer scope need not be observed.
    out = _fields(_obj(discounts=[_disc(_coupon(percent_off=10))], customer="cus_1", unit_amount=10000))
    assert out["recurring_discount_cents"] == 1000
    # Without one, an unobserved customer scope is still unknown.
    assert _fields(_obj(customer="cus_1"))["recurring_discount_basis"] == "unknown:customer_discounts_unobserved"


def test_pr_9_amount_off_in_another_currency_is_unknown():
    out = _fields(_obj(discounts=[_disc(_coupon(percent_off=None, amount_off=500, currency="eur"))]))
    assert out["recurring_discount_cents"] is None and out["recurring_discount_basis"] == "unknown:amount_off_currency"


def test_pr_10_legacy_object_resolves_a_matching_id():
    legacy = _disc(_coupon(), legacy=True)
    assert _fields(_obj(discounts=["di_1"], discount=legacy))["recurring_discount_cents"] == 29980
    assert _fields(_obj(discounts=["di_other"], discount=legacy))["recurring_discount_cents"] is None


def test_pr_11_live_mode_and_currency_only_when_established():
    assert _fields(_obj(livemode=False))["provider_livemode"] is False
    obj = _obj()
    del obj["livemode"]
    obj["items"]["data"][0]["price"].pop("currency")
    out = _fields(obj)
    assert "provider_livemode" not in out and "currency" not in out and out["recurring_discount_cents"] == 0
    obj = _obj(discounts=[_disc(_coupon())])
    obj["items"]["data"][0]["price"].pop("unit_amount")
    assert _fields(obj)["recurring_discount_basis"] == "unknown:gross_missing"


def test_pr_12_item_level_discounts_are_a_scope_of_their_own():
    # R-461-04: an empty subscription-level list with an unexpanded item discount is unknown, not 0.
    out = _fields(_obj(item_discounts=["di_item"], unit_amount=10000))
    assert out["recurring_discount_cents"] is None
    assert out["recurring_discount_basis"] == "unknown:item_discount_unexpanded"
    out = _fields(_obj(item_discounts=[_disc(_coupon(percent_off=10), id="di_item")], unit_amount=10000))
    assert out["recurring_discount_cents"] == 1000 and out["recurring_discount_basis"] == "coupon:forever:item"


def test_pr_13_product_restrictions_decide_applicability():
    # R-461-04: a coupon restricted to another product does not reduce this price.
    other = _coupon(applies_to={"products": ["prod_other"]})
    out = _fields(_obj(discounts=[_disc(other)], unit_amount=10000))
    assert out["recurring_discount_cents"] == 0 and out["recurring_discount_basis"] == "none"
    mine = _coupon(applies_to={"products": ["prod_other", "prod_this"]})
    out = _fields(_obj(discounts=[_disc(mine)], unit_amount=10000))
    assert out["recurring_discount_cents"] == 2000
    expanded = _obj(discounts=[_disc(mine)], unit_amount=10000)
    expanded["items"]["data"][0]["price"]["product"] = {"id": "prod_this", "object": "product"}
    assert _fields(expanded)["recurring_discount_cents"] == 2000
    out = _fields(_obj(discounts=[_disc(other)], product=None))
    assert out["recurring_discount_basis"] == "unknown:subscription_product_unknown"


def test_pr_14_quantity_and_multiple_items_are_unknown_not_guessed():
    assert _fields(_obj(quantity=2))["recurring_discount_basis"] == "unknown:quantity_unsupported"
    assert _fields(_obj(extra_items=1))["recurring_discount_basis"] == "unknown:multi_item_unsupported"
    assert _fields(_obj(quantity=None))["recurring_discount_cents"] == 0


def test_pr_15_a_customer_level_discount_applies_to_the_subscription():
    customer = {"id": "cus_1", "object": "customer", "discount": _disc(_coupon(percent_off=10))}
    out = _fields(_obj(customer=customer, unit_amount=10000))
    assert out["recurring_discount_cents"] == 1000 and out["recurring_discount_basis"] == "coupon:forever:customer"
    customer = {"id": "cus_1", "object": "customer", "discount": _disc("coupon_id")}
    assert _fields(_obj(customer=customer))["recurring_discount_basis"] == "unknown:customer_coupon_unexpanded"
    customer = {"id": "cus_1", "object": "customer"}  # expanded, but the discount key is missing
    assert _fields(_obj(customer=customer))["recurring_discount_basis"] == "unknown:customer_discounts_unobserved"


def test_pr_16_the_contract_treats_the_producers_unknown_as_unknown():
    row = {"status": "active", "billing_cycle": "monthly", "amount_cents": 10000, "provider_livemode": True,
           **_fields(_obj(item_discounts=["di_item"], unit_amount=10000))}
    pop = {"state": "included", "basis": "classified", "kind": "customer"}
    verdict = rr.classify_subscription(row, population=pop, now=NOW)
    assert verdict["basis"] == "unknown" and verdict["unknown_reasons"] == ["discount_unknown"]
    row = {"status": "active", "billing_cycle": "monthly", "amount_cents": 10000, "provider_livemode": True,
           **_fields(_obj(discounts=[_disc(_coupon(applies_to={"products": ["prod_other"]}))], unit_amount=10000))}
    verdict = rr.classify_subscription(row, population=pop, now=NOW)
    assert verdict["basis"] == "actual" and verdict["monthly_equivalent_cents"] == 10000


def _quiet_sync(monkeypatch):
    async def _noop(*a, **k):
        return {}
    monkeypatch.setattr(producer, "sync_account_subscription_by_id", _noop)
    monkeypatch.setattr(producer, "sync_dunning_state", _noop)


def _local_row(db, sid="sub_test_h", amount=6999):
    db.subscriptions.rows.append({"id": sid, "stripe_subscription_id": sid, "barn_id": "b1",
                                  "plan_tier_code": "starter_barn", "status": "active", "billing_cycle": "monthly",
                                  "stripe_price_id": "price_x", "amount_cents": amount})


def test_pr_h_subscription_updated_writes_the_fields_on_the_row(monkeypatch):
    _quiet_sync(monkeypatch)
    db = _RichDB()
    _local_row(db)
    pop = {"state": "included", "basis": "classified", "kind": "customer"}
    # The webhook shape: customer unexpanded → the discount scope is unknown.
    obj = _obj(id="sub_test_h", customer="cus_1", livemode=False, unit_amount=6999)
    asyncio.run(producer._h_subscription_updated(db, {"type": "customer.subscription.updated", "data": {"object": obj}}))
    row = db.subscriptions.rows[0]
    assert row["currency"] == "usd" and row["provider_livemode"] is False
    assert row["recurring_discount_cents"] is None
    assert row["recurring_discount_basis"] == "unknown:customer_discounts_unobserved"
    assert rr.classify_subscription(row, population=pop, now=NOW)["disposition"] == "excluded_test_mode"
    # A fully observed object (what the resync retrieve produces): established 0 → actual.
    obj2 = _obj(id="sub_test_h", livemode=True, unit_amount=6999)
    asyncio.run(producer._h_subscription_updated(db, {"type": "customer.subscription.updated", "data": {"object": obj2}}))
    row = db.subscriptions.rows[0]
    assert row["recurring_discount_cents"] == 0 and row["provider_livemode"] is True
    verdict = rr.classify_subscription(row, population=pop, now=NOW)
    assert verdict["basis"] == "actual" and verdict["monthly_equivalent_cents"] == 6999
    # A later unexpanded discount nulls the field (unknown), never stale.
    obj3 = _obj(id="sub_test_h", discounts=["di_9"], livemode=True, unit_amount=6999)
    asyncio.run(producer._h_subscription_updated(db, {"type": "customer.subscription.updated", "data": {"object": obj3}}))
    row = db.subscriptions.rows[0]
    assert row["recurring_discount_cents"] is None
    assert rr.classify_subscription(row, population=pop, now=NOW)["unknown_reasons"] == ["discount_unknown"]


def test_pr_d01_expanded_customer_is_persisted_as_its_id_on_every_path(monkeypatch):
    """R-461-D01: string and expanded Customer inputs, existing-row and bootstrap
    paths, real account synchronisation, string-id lookup and billing detail
    after a resync."""
    from core import subscription_records
    db = _RichDB()
    db.barns.rows.append({"id": "b1", "name": "Barn", "population": "customer"})
    db.plans.rows.append({"id": "starter_barn", "tier_code": "starter_barn", "monthly_price_cents": 6999,
                          "feature_limits": {"horses": 25}})
    monkeypatch.setattr(producer, "sync_dunning_state", _quiet_async({}))
    # Existing row, expanded customer through the real resync and real account sync.
    _local_row(db, amount=6999)
    fake = _FakeStripe(_obj(id="sub_test_h", customer=dict(EXPANDED_CUSTOMER), unit_amount=6999))
    monkeypatch.setattr(producer, "stripe_client", lambda *a, **k: fake)
    asyncio.run(producer.resync_subscription_from_stripe(db, "sub_test_h"))
    row = db.subscriptions.rows[0]
    assert row["stripe_customer_id"] == "cus_expanded" and row["recurring_discount_cents"] == 0
    assert asyncio.run(db.subscriptions.find_one({"stripe_customer_id": "cus_expanded"}))["id"] == "sub_test_h"
    for acct in db.account_subscriptions.rows:
        assert acct.get("stripe_customer_id") in (None, "cus_expanded"), acct
    assert "SENTINEL" not in repr(db.account_subscriptions.rows) + repr(db.subscriptions.rows)
    # Bootstrap (no local row) with an expanded customer; and a string customer on the existing path.
    boot = _obj(id="sub_test_boot", customer=dict(EXPANDED_CUSTOMER), unit_amount=6999,
                metadata={"barn_id": "b1", "plan_tier_code": "starter_barn", "billing_cycle": "monthly"})
    asyncio.run(producer._h_subscription_updated(db, {"type": "customer.subscription.updated", "data": {"object": boot}}))
    boot_row = next(r for r in db.subscriptions.rows if r["stripe_subscription_id"] == "sub_test_boot")
    assert boot_row["stripe_customer_id"] == "cus_expanded"
    plain = _obj(id="sub_test_h", customer="cus_plain", unit_amount=6999)
    asyncio.run(producer._h_subscription_updated(db, {"type": "customer.subscription.updated", "data": {"object": plain}}))
    assert db.subscriptions.rows[0]["stripe_customer_id"] == "cus_plain"
    created = _obj(id="sub_test_created", customer=dict(EXPANDED_CUSTOMER), unit_amount=6999,
                   metadata={"barn_id": "b1", "plan_tier_code": "starter_barn", "billing_cycle": "monthly"})
    asyncio.run(producer._h_subscription_created(db, {"type": "customer.subscription.created", "data": {"object": created}}))
    assert next(r for r in db.subscriptions.rows if r["stripe_subscription_id"] == "sub_test_created")["stripe_customer_id"] == "cus_expanded"
    # Billing detail after the resync renders (the customer id joins the event-id set as a string).
    db.subscriptions.rows[0]["stripe_customer_id"] = "cus_expanded"
    r = _billing_client(db).get("/api/admin/billing/subscriptions/sub_test_h")
    assert r.status_code == 200, r.text
    assert "SENTINEL" not in r.text


def _quiet_async(result):
    async def _noop(*a, **k):
        return result
    return _noop


class _FakeStripe:
    """The pinned client's shape: ``client.v1.subscriptions.retrieve(id, params=...)``."""

    def __init__(self, obj):
        self.calls = []
        outer = self

        class _Subs:
            def retrieve(self, sid, params=None, options=None):
                outer.calls.append((sid, params))
                return copy.deepcopy(obj)

        class _V1:
            subscriptions = _Subs()

        self.v1 = _V1()


EXPANDED_CUSTOMER = {"id": "cus_expanded", "object": "customer", "email": "owner@fixtures.equinesync.invalid",
                     "metadata": {"note": "SENTINEL-customer-metadata-DO-NOT-PERSIST"}, "discount": None}


def test_pr_rs_resync_resolves_the_pinned_shape_with_the_declared_expansions(monkeypatch):
    _quiet_sync(monkeypatch)
    real_money_fields = producer._recurring_money_fields

    def money_fields_at_fixture_time(obj, *, now_ts=NOW_TS):
        return real_money_fields(obj, now_ts=now_ts)

    # Keep the real producer and the fixture's fixed expiry on the same clock.
    monkeypatch.setattr(producer, "_recurring_money_fields", money_fields_at_fixture_time)
    db = _RichDB()
    _local_row(db, amount=10000)
    disc = _disc(_coupon(duration="repeating", duration_in_months=6, percent_off=None, amount_off=2000, currency="usd"),
                 end=_real_future_end())
    obj = _obj(id="sub_test_h", discounts=[disc], customer=dict(EXPANDED_CUSTOMER), unit_amount=10000)
    fake = _FakeStripe(obj)
    monkeypatch.setattr(producer, "stripe_client", lambda *a, **k: fake)
    out = asyncio.run(producer.resync_subscription_from_stripe(db, "sub_test_h"))
    # R-461-D01: the expanded customer is persisted as its id, never as the object.
    assert db.subscriptions.rows[0]["stripe_customer_id"] == "cus_expanded"
    assert "SENTINEL" not in repr(db.subscriptions.rows[0])
    assert fake.calls == [("sub_test_h", {"expand": list(producer.SUBSCRIPTION_RETRIEVE_EXPAND)})]
    assert producer.SUBSCRIPTION_RETRIEVE_EXPAND == (
        "discounts.source.coupon", "items.data.discounts", "customer.discount.source.coupon")
    row = db.subscriptions.rows[0]
    assert row["recurring_discount_cents"] == 2000 and row["recurring_discount_basis"] == "coupon:repeating:subscription"
    assert row["recurring_discount_end"] == producer._ts_to_iso(_real_future_end())
    assert out["amount_cents"] == 10000
    pop = {"state": "included", "basis": "classified", "kind": "customer"}
    assert rr.classify_subscription(row, population=pop, now=NOW)["monthly_equivalent_cents"] == 8000
    # Past the recorded end, the contract stops applying it without a new projection (N-461-01).
    later = datetime.fromtimestamp(_real_future_end() + 3600, tz=timezone.utc)
    assert rr.classify_subscription(row, population=pop, now=later)["monthly_equivalent_cents"] == 10000
    # An unresolved coupon reference through the same path stays unknown.
    fake2 = _FakeStripe(_obj(id="sub_test_h", discounts=[_disc("coupon_unexpanded")], unit_amount=10000))
    monkeypatch.setattr(producer, "stripe_client", lambda *a, **k: fake2)
    asyncio.run(producer.resync_subscription_from_stripe(db, "sub_test_h"))
    row = db.subscriptions.rows[0]
    assert row["recurring_discount_cents"] is None
    assert row["recurring_discount_basis"] == "unknown:subscription_coupon_unexpanded"


# ---------------------------------------------------------------------------
# EX-1, EX-2 (real database); EX-3; EX-4 (in-process)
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
        return await rr.compute_recurring_revenue(db, now=NOW)
    finally:
        await client.drop_database(name)
        client.close()


def test_ex_1_provenance_rows_contribute_zero_everywhere(harness_name):
    subs = _provenance(fixture_subscriptions())
    barns = _provenance(fixture_barns())
    for s in subs:
        s["population"] = "synthetic"
    for b in barns:
        b["population"] = "synthetic"
    summary, rows = asyncio.run(_in_harness(harness_name, subs, _provenance(fixture_users()), barns,
                                            _provenance(fixture_plans())))
    assert summary["currencies"] == {} and summary["conditional_value"] == {}
    assert summary["zero"] == {"active": 0, "past_due": 0}
    assert summary["unknown"] == {"active": 0, "past_due": 0, "reasons": {}}
    assert summary["excluded"] == {"trialing": 1, "cancelled": 1, "other_status": {"unpaid": 1}, "sandbox": 1,
                                   "test_mode": 0, "population": {"synthetic": 23}}
    assert summary["population"] == {"included": 0, "excluded": 27, "unknown": 0, "not_evaluated": 0,
                                     "unknown_reasons": {}}
    assert rr.headline_cents(summary) == 0 and rr.headline_cents(summary, bucket="past_due") == 0


def test_ex_2_a_classified_customer_workspace_with_provenance_is_unknown_never_included(harness_name):
    subs = _provenance(fixture_subscriptions()[:1])  # FX-S-MONTHLY billed to FX-B-1
    barns = _provenance(fixture_barns())  # FX-B-1 keeps population "customer" but now carries provenance
    summary, rows = asyncio.run(_in_harness(harness_name, subs, _provenance(fixture_users()), barns,
                                            _provenance(fixture_plans())))
    assert rows[0]["population"] == {"state": "unknown", "basis": "conflict", "kind": "synthetic"}
    assert rows[0]["disposition"] == "conditional"
    assert rr.headline_cents(summary) == 0
    assert summary["conditional_value"] == {"usd": {"active": _block(9999, 1), "past_due": _block()}}
    assert summary["unknown"]["reasons"] == {"population_conflict": 1}


def test_ex_4_purchaser_markers_and_platform_roles_do_not_decide_the_business():
    db = _db_with(
        subs=[_row("A", owner_user_id="u-uat", barn_id="cust", account_id="cust"),
              _row("B", owner_user_id="u-staff", barn_id="cust", account_id="cust"),
              _row("C", owner_user_id="u-uat", barn_id="uat-ws", account_id="uat-ws")],
        barns=[{"id": "cust", "population": "customer"}, {"id": "uat-ws", "uat_seed": True}],
        users=[{"id": "u-uat", "uat_seed": True}, {"id": "u-staff", "platform_role": "support_admin", "_privileged_session": proven_verdict()}])
    summary, rows = asyncio.run(rr.compute_recurring_revenue(db, now=NOW))
    assert rows[0]["disposition"] == "counted" and rows[1]["disposition"] == "counted"
    assert rows[2]["disposition"] == "excluded_population" and rows[2]["population"]["kind"] == "uat"
    assert rr.headline_cents(summary) == 2 * 9999 and summary["excluded"]["population"] == {"uat": 1}

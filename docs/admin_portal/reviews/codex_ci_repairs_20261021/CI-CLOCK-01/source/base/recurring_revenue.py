"""core/recurring_revenue.py — the one recurring-revenue calculation contract
(P01-F / ADM-008, Founder decision D-06 accepted with amendments 15 Oct 2026;
population per D-01c accepted 18 Oct 2026; Codex R-461-01..07 applied 19 Oct).

Both admin surfaces (`routes/admin_billing.py` overview and subscription
projection; `routes/admin_portal/dashboard.py` KPIs) call this module and
nothing else for monthly-equivalent recurring value. Three independent facts
are established for every `subscriptions` row and none of them hides another:

* **Population** (D-01c), resolved at the billing-workspace grain: the counted
  business is the workspace (`account_id`, else `barn_id`), never the purchaser
  and never the subscription row's own label. A workspace classified
  `customer` includes unless a seed / provenance marker or a conflicting row
  label contradicts it (then unknown); a workspace classified otherwise
  excludes (`unknown` stays unknown); a workspace without a classification is
  excluded by its markers or the row's markers / excluding label, and is
  otherwise **unknown** (absence of evidence never establishes a customer).
  The purchaser's classification is independent and is not read here.
* **Live mode**: a store row's `store_environment` (Production is live,
  anything else excluded as sandbox); a provider row's `provider_livemode`
  (True live, False excluded as test mode, missing **unknown**).
* **Value**: `actual` (explicit `amount_cents` > 0, recognised cycle,
  currency, explicit `recurring_discount_cents` that has not expired; net
  period amount ÷ months, half-up per subscription), `zero` (explicit 0: known,
  never a fallback, no further evidence needed), `catalog_estimate`
  (`amount_cents` absent: the plan's price for the row's cycle in the
  catalog's currency, a list-price estimate reported separately), or
  `unknown` with every reason named.

Status decides the bucket first: `active` and `past_due` are counted in
separate buckets; `trialing`, cancelled and every other status are excluded
and disclosed. A sandbox / test-mode row and a population-excluded row are
excluded. What remains is **counted** when population is included and live
mode is live, and **conditional** when population or live mode is unknown:
a conditional row's known value is reported per currency, bucket and basis
as `conditional_value` and never summed into a subtotal, and every unknown
fact it carries (population, live mode, value) is counted in `unknown`.

Sums are per currency and never combined. Every total carries
``PROVISIONAL_LABEL``. Reads are exhausted (no length cap); a read failure
propagates so the caller reports the metric unavailable, never 0.
"""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
from typing import Any, Dict, Iterable, List, Mapping, Optional, Tuple

from core.billing_provisioning import CATALOG_CURRENCY, CYCLE_MONTHS, CYCLE_PRICE_FIELD

CONTRACT_VERSION = ("D-06 (accepted with amendments 15 Oct 2026); population per D-01c (18 Oct 2026); "
                    "R-461 corrections 19 Oct 2026")
PROVISIONAL_LABEL = "Provisional — derived exclusions; classification incomplete"
COUNT_GRAIN = ("subscription rows; population classified through each row's billing workspace; "
               "zero and unknown counts span all currencies and rows without a currency")
CONDITIONAL_LABEL = ("value of rows whose population or live mode is unknown, by currency, bucket and basis; "
                     "never summed into a subtotal")

COUNTED_BUCKETS = {"active": "active", "past_due": "past_due"}
EXCLUDED_TRIALING = ("trialing",)
EXCLUDED_CANCELLED = ("canceled", "cancelled", "expired")

POPULATION_VALUES = ("customer", "internal_staff", "founder", "uat", "demo", "synthetic", "unknown")
_EXCLUDING_POPULATIONS = ("internal_staff", "founder", "uat", "demo", "synthetic")

# Seed / provenance markers that exclude (APG-00_ENTITY_MAP.md §4): presence counts.
_MARKER_KINDS: Tuple[Tuple[str, str], ...] = (
    ("fixture_provenance", "synthetic"),
    ("uat_seed", "uat"), ("uat_seed_key", "uat"), ("uat_id", "uat"),
    ("demo_seed", "demo"), ("demo_seed_key", "demo"),
    ("local_demo_seed", "demo"),
)
_SEED_SIGNUP_SOURCES = ("phase_admin_8_seed",)

SUBSCRIPTION_FIELDS: Dict[str, int] = {
    "_id": 0, "id": 1, "stripe_subscription_id": 1, "status": 1, "billing_cycle": 1,
    "amount_cents": 1, "currency": 1, "recurring_discount_cents": 1, "recurring_discount_end": 1,
    "plan_tier_code": 1, "store_environment": 1, "provider_livemode": 1, "population": 1,
    "owner_user_id": 1, "barn_id": 1, "account_id": 1, "trial_end": 1,
    "fixture_provenance": 1, "uat_seed": 1, "uat_seed_key": 1, "uat_id": 1,
    "demo_seed": 1, "demo_seed_key": 1, "local_demo_seed": 1,
}
WORKSPACE_POPULATION_FIELDS: Dict[str, int] = {
    "_id": 0, "id": 1, "population": 1, "signup_source": 1,
    "fixture_provenance": 1, "uat_seed": 1, "uat_seed_key": 1, "uat_id": 1,
    "demo_seed": 1, "demo_seed_key": 1, "local_demo_seed": 1,
}
PLAN_FIELDS: Dict[str, int] = {
    "_id": 0, "tier_code": 1, "monthly_price_cents": 1, "six_month_price_cents": 1, "annual_price_cents": 1,
}
_IN_CHUNK = 1000


def half_up(numerator: int, denominator: int) -> int:
    """``numerator / denominator`` in cents, rounded half-up (never banker's)."""
    return int((Decimal(numerator) / Decimal(denominator)).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def _is_cents(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _marker_kind(doc: Optional[Mapping[str, Any]]) -> Optional[str]:
    if not doc:
        return None
    for field, kind in _MARKER_KINDS:
        if doc.get(field):
            return kind
    if (doc.get("signup_source") or "") in _SEED_SIGNUP_SOURCES:
        return "internal_staff"
    return None


def _explicit(doc: Optional[Mapping[str, Any]]) -> Optional[str]:
    if not doc or doc.get("population") in (None, ""):
        return None
    return str(doc.get("population"))


def derive_population(sub: Mapping[str, Any], workspace: Optional[Mapping[str, Any]] = None) -> Dict[str, Any]:
    """D-01c population for the business a subscription bills (R-461-01/02).

    The billing workspace is the only evidence that can *include*. The
    subscription row's own label and markers can exclude or contradict; the
    purchaser is not read (people are classified independently of their
    businesses). Returns ``{"state": included|excluded|unknown, "basis", "kind"}``.
    """
    ws_explicit, ws_marker = _explicit(workspace), _marker_kind(workspace)
    row_explicit, row_marker = _explicit(sub), _marker_kind(sub)
    if workspace is None:
        return {"state": "unknown", "basis": "workspace_missing", "kind": "unresolved"}
    if ws_explicit == "customer":
        if ws_marker:
            return {"state": "unknown", "basis": "conflict", "kind": ws_marker}
        if row_marker:
            return {"state": "unknown", "basis": "conflict", "kind": row_marker}
        if row_explicit not in (None, "customer"):
            return {"state": "unknown", "basis": "conflict", "kind": row_explicit}
        return {"state": "included", "basis": "classified", "kind": "customer"}
    if ws_explicit in _EXCLUDING_POPULATIONS:
        return {"state": "excluded", "basis": "classified", "kind": ws_explicit}
    if ws_explicit == "unknown":
        return {"state": "unknown", "basis": "classified_unknown", "kind": "unknown"}
    if ws_explicit is not None:
        return {"state": "unknown", "basis": "unrecognised", "kind": ws_explicit}
    if ws_marker:
        return {"state": "excluded", "basis": "marker", "kind": ws_marker}
    if row_marker:
        return {"state": "excluded", "basis": "marker", "kind": row_marker}
    if row_explicit in _EXCLUDING_POPULATIONS:
        return {"state": "excluded", "basis": "row_classified", "kind": row_explicit}
    if row_explicit == "customer":
        return {"state": "unknown", "basis": "row_label_only", "kind": "unresolved"}
    if row_explicit is not None:
        return {"state": "unknown", "basis": "unrecognised", "kind": row_explicit}
    return {"state": "unknown", "basis": "no_evidence", "kind": "unclassified"}


def _live_mode(sub: Mapping[str, Any]) -> Dict[str, Any]:
    env = sub.get("store_environment")
    if env not in (None, ""):
        if str(env).strip().lower() == "production":
            return {"state": "live", "reason": None}
        return {"state": "excluded", "reason": "sandbox"}
    flag = sub.get("provider_livemode")
    if flag is True:
        return {"state": "live", "reason": None}
    if flag is False:
        return {"state": "excluded", "reason": "test_mode"}
    return {"state": "unknown", "reason": "livemode_unknown"}


def _discount_expired(sub: Mapping[str, Any], now: datetime) -> bool:
    """N-461-01: a stored repeating discount whose recorded end has passed no
    longer applies; the stored end is the evidence, re-evaluated at read time."""
    end = sub.get("recurring_discount_end")
    if end in (None, ""):
        return False
    try:
        if isinstance(end, (int, float)) and not isinstance(end, bool):
            end_dt = datetime.fromtimestamp(float(end), tz=timezone.utc)
        else:
            end_dt = datetime.fromisoformat(str(end).replace("Z", "+00:00"))
            if end_dt.tzinfo is None:
                end_dt = end_dt.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return False
    return end_dt <= now


def _value(sub: Mapping[str, Any], plans_by_tier: Optional[Mapping[str, Mapping[str, Any]]],
           now: datetime) -> Dict[str, Any]:
    amount = sub.get("amount_cents")
    cycle = sub.get("billing_cycle")
    currency = sub.get("currency")
    currency = str(currency).strip().lower() if currency not in (None, "") else None
    reasons: List[str] = []

    if amount is None:
        tier = sub.get("plan_tier_code")
        plan = (plans_by_tier or {}).get(tier) if tier else None
        if cycle in (None, ""):
            reasons.append("cycle_missing")
        elif cycle not in CYCLE_MONTHS:
            reasons.append("cycle_unrecognised")
        if not tier:
            reasons.append("plan_missing")
        elif plan is None:
            reasons.append("plan_unknown")
        if currency is not None and currency != CATALOG_CURRENCY:
            reasons.append("currency_mismatch_catalog")
        if reasons:
            return {"basis": "unknown", "monthly_equivalent_cents": None, "currency": currency, "unknown_reasons": reasons}
        price = plan.get(CYCLE_PRICE_FIELD[cycle])
        if not _is_cents(price) or price < 0:
            return {"basis": "unknown", "monthly_equivalent_cents": None, "currency": currency,
                    "unknown_reasons": ["catalog_no_price"]}
        return {"basis": "catalog_estimate", "monthly_equivalent_cents": half_up(price, CYCLE_MONTHS[cycle]),
                "currency": CATALOG_CURRENCY, "unknown_reasons": []}

    if not _is_cents(amount) or amount < 0:
        return {"basis": "unknown", "monthly_equivalent_cents": None, "currency": currency,
                "unknown_reasons": ["amount_invalid"]}
    if amount == 0:
        return {"basis": "zero", "monthly_equivalent_cents": 0, "currency": currency, "unknown_reasons": []}

    if cycle in (None, ""):
        reasons.append("cycle_missing")
    elif cycle not in CYCLE_MONTHS:
        reasons.append("cycle_unrecognised")
    if currency is None:
        reasons.append("currency_missing")
    discount = sub.get("recurring_discount_cents")
    if discount is None:
        reasons.append("discount_unknown")
    elif not _is_cents(discount) or discount < 0:
        reasons.append("discount_invalid")
    if reasons:
        return {"basis": "unknown", "monthly_equivalent_cents": None, "currency": currency, "unknown_reasons": reasons}
    if _discount_expired(sub, now):
        discount = 0
    net_period = max(amount - discount, 0)
    return {"basis": "actual", "monthly_equivalent_cents": half_up(net_period, CYCLE_MONTHS[cycle]),
            "currency": currency, "unknown_reasons": []}


def classify_subscription(sub: Mapping[str, Any],
                          plans_by_tier: Optional[Mapping[str, Mapping[str, Any]]] = None,
                          population: Optional[Mapping[str, Any]] = None,
                          now: Optional[datetime] = None) -> Dict[str, Any]:
    """The contract's verdict for one row: population, live mode and value are
    each reported; ``disposition`` combines them. ``population`` None means the
    caller did not evaluate it (a per-row projection); such a row is never
    summarised as counted."""
    now = now or datetime.now(timezone.utc)
    status = str(sub.get("status") or "").strip().lower()
    live = _live_mode(sub)
    out: Dict[str, Any] = {
        "subscription_id": sub.get("stripe_subscription_id") or sub.get("id"),
        "status": status or None,
        "bucket": COUNTED_BUCKETS.get(status),
        "disposition": None,
        "population": dict(population) if population else {"state": "not_evaluated", "basis": None, "kind": None},
        "live": live,
        **_value(sub, plans_by_tier, now),
    }
    if status in EXCLUDED_TRIALING:
        out["disposition"] = "excluded_trialing"
    elif status in EXCLUDED_CANCELLED:
        out["disposition"] = "excluded_cancelled"
    elif status not in COUNTED_BUCKETS:
        out["disposition"] = "excluded_status"
    elif live["state"] == "excluded":
        out["disposition"] = f"excluded_{live['reason']}"
    elif out["population"]["state"] == "excluded":
        out["disposition"] = "excluded_population"
    elif out["population"]["state"] == "included" and live["state"] == "live":
        out["disposition"] = "counted"
    else:
        out["disposition"] = "conditional"
    return out


def _bucket_block() -> Dict[str, int]:
    return {"actual_cents": 0, "actual_count": 0, "estimated_cents": 0, "estimated_count": 0}


def _add_value(table: Dict[str, Dict[str, Dict[str, int]]], row: Mapping[str, Any]) -> None:
    cur, bucket, basis = row.get("currency"), row.get("bucket"), row.get("basis")
    if basis not in ("actual", "catalog_estimate") or not cur or bucket not in ("active", "past_due"):
        return
    block = table.setdefault(cur, {"active": _bucket_block(), "past_due": _bucket_block()})[bucket]
    key = "actual" if basis == "actual" else "estimated"
    block[f"{key}_cents"] += int(row["monthly_equivalent_cents"])
    block[f"{key}_count"] += 1


def _count(table: Dict[str, int], key: str) -> None:
    table[key] = table.get(key, 0) + 1


def summarise(rows: Iterable[Mapping[str, Any]]) -> Dict[str, Any]:
    """Sum classified rows into the response contract both surfaces return."""
    currencies: Dict[str, Dict[str, Dict[str, int]]] = {}
    conditional: Dict[str, Dict[str, Dict[str, int]]] = {}
    zero = {"active": 0, "past_due": 0}
    unknown: Dict[str, Any] = {"active": 0, "past_due": 0, "reasons": {}}
    excluded: Dict[str, Any] = {"trialing": 0, "cancelled": 0, "other_status": {}, "sandbox": 0, "test_mode": 0,
                                "population": {}}
    population: Dict[str, Any] = {"included": 0, "excluded": 0, "unknown": 0, "not_evaluated": 0, "unknown_reasons": {}}
    live_cov = {"live": 0, "excluded": 0, "unknown": 0}
    total = 0
    for row in rows:
        total += 1
        pop = row.get("population") or {}
        if pop.get("state") in ("included", "excluded", "unknown"):
            population[pop["state"]] += 1
            if pop["state"] == "unknown":
                _count(population["unknown_reasons"], pop.get("basis") or "unspecified")
        else:
            population["not_evaluated"] += 1
        live = row.get("live") or {}
        if live.get("state") in live_cov:
            live_cov[live["state"]] += 1

        disp = row.get("disposition")
        if disp == "excluded_trialing":
            excluded["trialing"] += 1
        elif disp == "excluded_cancelled":
            excluded["cancelled"] += 1
        elif disp == "excluded_status":
            _count(excluded["other_status"], row.get("status") or "missing")
        elif disp == "excluded_sandbox":
            excluded["sandbox"] += 1
        elif disp == "excluded_test_mode":
            excluded["test_mode"] += 1
        elif disp == "excluded_population":
            _count(excluded["population"], pop.get("kind") or "unspecified")
        elif disp in ("counted", "conditional"):
            bucket = row.get("bucket")
            reasons: List[str] = []
            if disp == "conditional":
                if pop.get("state") == "unknown":
                    reasons.append(f"population_{pop.get('basis') or 'unspecified'}")
                elif pop.get("state") != "included":
                    reasons.append("population_not_evaluated")
                if live.get("state") == "unknown":
                    reasons.append(live.get("reason") or "livemode_unknown")
            if row.get("basis") == "unknown":
                reasons.extend(row.get("unknown_reasons") or ["unspecified"])
            if reasons:
                unknown[bucket] += 1
                for reason in reasons:
                    _count(unknown["reasons"], reason)
            if disp == "counted":
                if row.get("basis") == "zero":
                    zero[bucket] += 1
                else:
                    _add_value(currencies, row)
            else:
                _add_value(conditional, row)
    return {
        "contract": CONTRACT_VERSION,
        "label": PROVISIONAL_LABEL,
        # R-461-D03: every count in this summary is a count of subscription
        # rows (population is resolved through each row's billing workspace;
        # one workspace with two subscriptions counts twice), and `zero` /
        # `unknown` span every currency and rows without one.
        "count_grain": COUNT_GRAIN,
        "subscriptions_total": total,
        "currencies": currencies,
        "zero": zero,
        "unknown": unknown,
        "conditional_label": CONDITIONAL_LABEL,
        "conditional_value": conditional,
        "excluded": excluded,
        "population": population,
        "live": live_cov,
    }


def headline_cents(summary: Mapping[str, Any], currency: str = CATALOG_CURRENCY, bucket: str = "active") -> int:
    """The counted subtotal supported by actual amounts for one currency and
    bucket (a genuine 0 when that currency has no such rows; the unknown,
    conditional and estimated figures sit beside it in the summary)."""
    return int((summary.get("currencies") or {}).get(currency, {}).get(bucket, {}).get("actual_cents", 0))


async def _exhaust(cursor) -> List[Dict[str, Any]]:
    """Every row of a cursor (R-461-07: no length cap, no silent first page)."""
    out: List[Dict[str, Any]] = []
    async for row in cursor:
        out.append(row)
    return out


async def load_subscriptions(db) -> List[Dict[str, Any]]:
    return await _exhaust(db.subscriptions.find({}, SUBSCRIPTION_FIELDS))


async def load_plans_by_tier(db) -> Dict[str, Dict[str, Any]]:
    plans = await _exhaust(db.plans.find({}, PLAN_FIELDS))
    return {p["tier_code"]: p for p in plans if p.get("tier_code")}


async def load_workspaces(db, ids: Iterable[str]) -> Dict[str, Dict[str, Any]]:
    wanted = sorted({i for i in ids if i})
    out: Dict[str, Dict[str, Any]] = {}
    for start in range(0, len(wanted), _IN_CHUNK):
        chunk = wanted[start:start + _IN_CHUNK]
        for b in await _exhaust(db.barns.find({"id": {"$in": chunk}}, WORKSPACE_POPULATION_FIELDS)):
            if b.get("id"):
                out[b["id"]] = b
    return out


def workspace_id(sub: Mapping[str, Any]) -> Optional[str]:
    return sub.get("account_id") or sub.get("barn_id")


async def compute_recurring_revenue(db, *, subs: Optional[List[Dict[str, Any]]] = None,
                                    plans_by_tier: Optional[Mapping[str, Mapping[str, Any]]] = None,
                                    now: Optional[datetime] = None
                                    ) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    """Load (or take) every subscription, resolve each row's business
    population from its billing workspace, classify and summarise. Returns
    (summary, rows). Any read failure propagates: the caller's MetricSet turns
    it into an unavailable metric, never a zero."""
    if subs is None:
        subs = await load_subscriptions(db)
    if plans_by_tier is None:
        plans_by_tier = await load_plans_by_tier(db)
    workspaces = await load_workspaces(db, (workspace_id(s) for s in subs))
    now = now or datetime.now(timezone.utc)
    rows: List[Dict[str, Any]] = []
    for s in subs:
        ws = workspaces.get(workspace_id(s)) if workspace_id(s) else None
        rows.append(classify_subscription(s, plans_by_tier, derive_population(s, ws), now=now))
    return summarise(rows), rows

"""core/recurring_revenue.py — the one recurring-revenue calculation contract
(P01-F / ADM-008, Founder decision D-06 accepted with amendments 15 Oct 2026;
population coverage per D-01c accepted 18 Oct 2026).

Both admin surfaces (`routes/admin_billing.py` overview and subscription
projection; `routes/admin_portal/dashboard.py` KPIs) call this module and
nothing else for monthly-equivalent recurring value. The rules, in the order
they are applied to one `subscriptions` row:

1. Status. ``active`` and ``past_due`` are counted, in separate buckets
   (past-due recurring value is shown separately, never in the active
   subtotal). ``trialing`` and cancelled rows are excluded. Any other status
   is excluded and disclosed under its own name.
2. Live mode. A store row's ``store_environment`` is its evidence: Production
   is live, anything else is excluded as sandbox. A provider row's
   ``provider_livemode`` (written by the Stripe webhook projection) is its
   evidence: True is live, False is excluded as test mode, missing is
   **unknown** (D-01c: missing live-mode evidence is unknown, not live).
3. Population (D-01c, derived rules until the field and backfill exist). An
   explicit ``population`` on the subscription, its owner or its workspace is
   read first; a seed or fixture-provenance marker excludes; an explicit
   ``customer`` that conflicts with a marker is unknown; an owner holding a
   platform role with no explicit classification is unknown (a staff login
   does not by itself exclude a customer's barn, nor prove one); a row with
   no classification and no marker is included as **derived**. Every total
   this module produces carries ``PROVISIONAL_LABEL``.
4. Value basis, one of:
   ``actual``   an explicit ``amount_cents`` > 0 with a recognised
                ``billing_cycle``, a ``currency`` and explicit
                ``recurring_discount_cents``; the net period amount
                (amount − recurring discount, floor 0) is divided by the
                cycle's months and rounded half-up per subscription.
   ``zero``     an explicit ``amount_cents`` of 0: legitimate, known, never a
                fallback, and needing no currency or discount (0 net of any
                discount is 0).
   ``catalog_estimate``  ``amount_cents`` absent (None): the catalog price of
                the row's ``plan_tier_code`` for the row's **cycle**, in the
                catalog's currency, rounded the same way. It is a list-price
                estimate (not net of any discount) and is reported as a
                separate estimated contribution, outside the actual subtotal.
   ``unknown``  anything else, with every reason named: amount invalid,
                cycle missing or unrecognised, currency missing, discount
                information missing or invalid, plan or catalog price
                missing, a row currency that is not the catalog's.
5. Sum per currency, per bucket, per basis. Currencies are never combined.
   Unknown rows are counted (and their known value, when population is the
   only unknown, stays visible) but never summed into a subtotal.

Missing currency is never read as USD. Missing discount information is never
read as "no discount". An explicit zero never triggers a fallback.
"""
from __future__ import annotations

from decimal import Decimal, ROUND_HALF_UP
from typing import Any, Dict, Iterable, List, Mapping, Optional, Tuple

from core.billing_provisioning import CATALOG_CURRENCY, CYCLE_MONTHS, CYCLE_PRICE_FIELD

CONTRACT_VERSION = "D-06 (accepted with amendments 15 Oct 2026); population per D-01c (18 Oct 2026)"
PROVISIONAL_LABEL = "Provisional — derived exclusions; classification incomplete"

# Status → bucket. Everything else is excluded and disclosed by name.
COUNTED_BUCKETS = {"active": "active", "past_due": "past_due"}
EXCLUDED_TRIALING = ("trialing",)
EXCLUDED_CANCELLED = ("canceled", "cancelled", "expired")

# Population classifications (D-01c). ``customer`` includes; ``unknown`` is
# unknown; the rest exclude.
POPULATION_VALUES = ("customer", "internal_staff", "founder", "uat", "demo", "synthetic", "unknown")
_EXCLUDING_POPULATIONS = ("internal_staff", "founder", "uat", "demo", "synthetic")

# Seed / provenance markers that exclude (APG-00_ENTITY_MAP.md §4). The
# marker's presence (any non-empty value) is what counts.
_MARKER_KINDS: Tuple[Tuple[str, str], ...] = (
    ("fixture_provenance", "synthetic"),
    ("uat_seed", "uat"), ("uat_seed_key", "uat"), ("uat_id", "uat"),
    ("demo_seed", "demo"), ("demo_seed_key", "demo"),
    ("local_demo_seed", "demo"),
)
_SEED_SIGNUP_SOURCES = ("phase_admin_8_seed",)

# Projection every caller should use when loading rows for this contract.
SUBSCRIPTION_FIELDS: Dict[str, int] = {
    "_id": 0, "id": 1, "stripe_subscription_id": 1, "status": 1, "billing_cycle": 1,
    "amount_cents": 1, "currency": 1, "recurring_discount_cents": 1, "plan_tier_code": 1,
    "store_environment": 1, "provider_livemode": 1, "population": 1,
    "owner_user_id": 1, "barn_id": 1, "account_id": 1, "trial_end": 1,
    "fixture_provenance": 1, "uat_seed": 1, "uat_seed_key": 1, "uat_id": 1,
    "demo_seed": 1, "demo_seed_key": 1, "local_demo_seed": 1,
}
USER_POPULATION_FIELDS: Dict[str, int] = {
    "_id": 0, "id": 1, "population": 1, "platform_role": 1, "signup_source": 1,
    "fixture_provenance": 1, "uat_seed": 1, "uat_seed_key": 1, "uat_id": 1,
    "demo_seed": 1, "demo_seed_key": 1, "local_demo_seed": 1,
}
WORKSPACE_POPULATION_FIELDS: Dict[str, int] = {
    "_id": 0, "id": 1, "population": 1,
    "fixture_provenance": 1, "uat_seed": 1, "uat_seed_key": 1, "uat_id": 1,
    "demo_seed": 1, "demo_seed_key": 1, "local_demo_seed": 1,
}
PLAN_FIELDS: Dict[str, int] = {
    "_id": 0, "tier_code": 1, "monthly_price_cents": 1, "six_month_price_cents": 1, "annual_price_cents": 1,
}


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


def derive_population(sub: Mapping[str, Any], owner: Optional[Mapping[str, Any]] = None,
                      workspace: Optional[Mapping[str, Any]] = None) -> Dict[str, Any]:
    """D-01c derived population for one subscription.

    Returns ``{"state": included|excluded|unknown, "basis": classified|derived|
    marker|conflict|platform_role|unrecognised, "kind": <population or marker kind>}``.
    """
    docs = [d for d in (sub, owner, workspace) if d]
    explicit = next((str(d.get("population")) for d in docs if d.get("population") not in (None, "")), None)
    marker = next((k for k in (_marker_kind(d) for d in docs) if k), None)
    if explicit is not None:
        if explicit == "customer":
            if marker:
                return {"state": "unknown", "basis": "conflict", "kind": marker}
            return {"state": "included", "basis": "classified", "kind": "customer"}
        if explicit == "unknown":
            return {"state": "unknown", "basis": "classified", "kind": "unknown"}
        if explicit in _EXCLUDING_POPULATIONS:
            return {"state": "excluded", "basis": "classified", "kind": explicit}
        return {"state": "unknown", "basis": "unrecognised", "kind": explicit}
    if marker:
        return {"state": "excluded", "basis": "marker", "kind": marker}
    if owner and (owner.get("platform_role") or "").strip():
        return {"state": "unknown", "basis": "platform_role", "kind": "platform_role"}
    return {"state": "included", "basis": "derived", "kind": "customer"}


def _live_mode(sub: Mapping[str, Any]) -> Tuple[str, Optional[str]]:
    """(live|excluded|unknown, detail)."""
    env = sub.get("store_environment")
    if env not in (None, ""):
        return ("live", None) if str(env).strip().lower() == "production" else ("excluded", "sandbox")
    flag = sub.get("provider_livemode")
    if flag is True:
        return "live", None
    if flag is False:
        return "excluded", "test_mode"
    return "unknown", "livemode_unknown"


def _value(sub: Mapping[str, Any], plans_by_tier: Optional[Mapping[str, Mapping[str, Any]]]) -> Dict[str, Any]:
    """Basis and monthly-equivalent value for one row, ignoring status and population."""
    amount = sub.get("amount_cents")
    cycle = sub.get("billing_cycle")
    currency = sub.get("currency")
    currency = str(currency).strip().lower() if currency not in (None, "") else None
    reasons: List[str] = []

    if amount is None:
        # Catalog estimate: by plan AND cycle, in the catalog's currency.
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
    net_period = max(amount - discount, 0)
    return {"basis": "actual", "monthly_equivalent_cents": half_up(net_period, CYCLE_MONTHS[cycle]),
            "currency": currency, "unknown_reasons": []}


def classify_subscription(sub: Mapping[str, Any],
                          plans_by_tier: Optional[Mapping[str, Mapping[str, Any]]] = None,
                          population: Optional[Mapping[str, Any]] = None) -> Dict[str, Any]:
    """The contract's verdict for one row. ``population`` is the result of
    `derive_population` (None when the caller has not evaluated it; such a row
    is valued but its population is reported as not evaluated)."""
    status = str(sub.get("status") or "").strip().lower()
    out: Dict[str, Any] = {
        "subscription_id": sub.get("stripe_subscription_id") or sub.get("id"),
        "status": status or None,
        "bucket": COUNTED_BUCKETS.get(status),
        "disposition": None,
        "population": dict(population) if population else {"state": "not_evaluated", "basis": None, "kind": None},
        **_value(sub, plans_by_tier),
    }
    if status in EXCLUDED_TRIALING:
        out["disposition"] = "excluded_trialing"
        return out
    if status in EXCLUDED_CANCELLED:
        out["disposition"] = "excluded_cancelled"
        return out
    if status not in COUNTED_BUCKETS:
        out["disposition"] = "excluded_status"
        return out
    live, detail = _live_mode(sub)
    if live == "excluded":
        out["disposition"] = f"excluded_{detail}"
        return out
    if population and population.get("state") == "excluded":
        out["disposition"] = "excluded_population"
        return out
    if population and population.get("state") == "unknown":
        out["disposition"] = "unknown_population"
        return out
    if live == "unknown":
        out["disposition"] = "counted"
        out["basis"] = "unknown"
        out["monthly_equivalent_cents"] = None
        out["unknown_reasons"] = [detail] + list(out["unknown_reasons"])
        return out
    out["disposition"] = "counted"
    return out


def _bucket_block() -> Dict[str, int]:
    return {"actual_cents": 0, "actual_count": 0, "estimated_cents": 0, "estimated_count": 0}


def summarise(rows: Iterable[Mapping[str, Any]]) -> Dict[str, Any]:
    """Sum classified rows into the response contract both surfaces return."""
    currencies: Dict[str, Dict[str, Dict[str, int]]] = {}
    zero = {"active": 0, "past_due": 0}
    unknown = {"active": 0, "past_due": 0, "reasons": {}}
    excluded: Dict[str, Any] = {"trialing": 0, "cancelled": 0, "other_status": {}, "sandbox": 0, "test_mode": 0,
                                "population": {}}
    population = {"included_classified": 0, "included_derived": 0, "excluded": 0, "unknown": 0, "not_evaluated": 0}
    population_unknown_value: Dict[str, int] = {}
    total = 0
    for row in rows:
        total += 1
        pop = row.get("population") or {}
        state, basis = pop.get("state"), pop.get("basis")
        if state == "included":
            population["included_classified" if basis == "classified" else "included_derived"] += 1
        elif state == "excluded":
            population["excluded"] += 1
        elif state == "unknown":
            population["unknown"] += 1
        else:
            population["not_evaluated"] += 1

        disp = row.get("disposition")
        if disp == "excluded_trialing":
            excluded["trialing"] += 1
            continue
        if disp == "excluded_cancelled":
            excluded["cancelled"] += 1
            continue
        if disp == "excluded_status":
            key = row.get("status") or "missing"
            excluded["other_status"][key] = excluded["other_status"].get(key, 0) + 1
            continue
        if disp == "excluded_sandbox":
            excluded["sandbox"] += 1
            continue
        if disp == "excluded_test_mode":
            excluded["test_mode"] += 1
            continue
        if disp == "excluded_population":
            kind = pop.get("kind") or "unspecified"
            excluded["population"][kind] = excluded["population"].get(kind, 0) + 1
            continue
        if disp == "unknown_population":
            cur, cents = row.get("currency"), row.get("monthly_equivalent_cents")
            if row.get("basis") in ("actual", "catalog_estimate") and cur and cents is not None:
                population_unknown_value[cur] = population_unknown_value.get(cur, 0) + int(cents)
            continue
        bucket = row.get("bucket")
        if bucket not in ("active", "past_due"):
            continue
        basis = row.get("basis")
        if basis == "zero":
            zero[bucket] += 1
            continue
        if basis == "unknown":
            unknown[bucket] += 1
            for reason in row.get("unknown_reasons") or ["unspecified"]:
                unknown["reasons"][reason] = unknown["reasons"].get(reason, 0) + 1
            continue
        cur = row.get("currency")
        block = currencies.setdefault(cur, {"active": _bucket_block(), "past_due": _bucket_block()})[bucket]
        if basis == "actual":
            block["actual_cents"] += int(row["monthly_equivalent_cents"])
            block["actual_count"] += 1
        elif basis == "catalog_estimate":
            block["estimated_cents"] += int(row["monthly_equivalent_cents"])
            block["estimated_count"] += 1
    return {
        "contract": CONTRACT_VERSION,
        "label": PROVISIONAL_LABEL,
        "subscriptions_total": total,
        "currencies": currencies,
        "zero": zero,
        "unknown": unknown,
        "excluded": excluded,
        "population": population,
        "population_unknown_value": population_unknown_value,
    }


def headline_cents(summary: Mapping[str, Any], currency: str = CATALOG_CURRENCY, bucket: str = "active") -> int:
    """The subtotal supported by actual amounts for one currency and bucket
    (0 when that currency has no such rows: a genuine zero, with the unknown
    and estimated counts beside it in the summary)."""
    return int((summary.get("currencies") or {}).get(currency, {}).get(bucket, {}).get("actual_cents", 0))


async def load_plans_by_tier(db) -> Dict[str, Dict[str, Any]]:
    plans = await db.plans.find({}, PLAN_FIELDS).to_list(length=1000)
    return {p["tier_code"]: p for p in plans if p.get("tier_code")}


async def compute_recurring_revenue(db, *, subs: Optional[List[Dict[str, Any]]] = None,
                                    plans_by_tier: Optional[Mapping[str, Mapping[str, Any]]] = None
                                    ) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    """Load (or take) every subscription, resolve each row's population from
    its owner and workspace, classify and summarise. Returns (summary, rows).
    Any read failure propagates: the caller's MetricSet turns it into an
    unavailable metric, never a zero."""
    if subs is None:
        subs = await db.subscriptions.find({}, SUBSCRIPTION_FIELDS).to_list(length=100_000)
    if plans_by_tier is None:
        plans_by_tier = await load_plans_by_tier(db)
    owner_ids = sorted({s["owner_user_id"] for s in subs if s.get("owner_user_id")})
    workspace_ids = sorted({w for s in subs for w in (s.get("account_id"), s.get("barn_id")) if w})
    owners: Dict[str, Dict[str, Any]] = {}
    workspaces: Dict[str, Dict[str, Any]] = {}
    if owner_ids:
        for u in await db.users.find({"id": {"$in": owner_ids}}, USER_POPULATION_FIELDS).to_list(length=100_000):
            if u.get("id"):
                owners[u["id"]] = u
    if workspace_ids:
        for b in await db.barns.find({"id": {"$in": workspace_ids}}, WORKSPACE_POPULATION_FIELDS).to_list(length=100_000):
            if b.get("id"):
                workspaces[b["id"]] = b
    rows: List[Dict[str, Any]] = []
    for s in subs:
        owner = owners.get(s.get("owner_user_id")) if s.get("owner_user_id") else None
        workspace = workspaces.get(s.get("account_id") or s.get("barn_id"))
        rows.append(classify_subscription(s, plans_by_tier, derive_population(s, owner, workspace)))
    return summarise(rows), rows

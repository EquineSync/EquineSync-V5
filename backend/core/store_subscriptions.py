"""Store-sourced subscriptions: the entitlement source model (FD-2026-09-11-03).

Subscriptions may be bought inside the iOS and Android apps through Apple
In-App Purchase and Google Play Billing, with RevenueCat as the store-billing
layer. This module is the vocabulary and the rules; it talks to no store, no
RevenueCat, and no Stripe:

- the store product catalogue: one product id per priced tier and billing
  cycle the stores sell, identical on both stores, at web parity
  (``com.equinesync.app.<tier>.<monthly|six_month|annual>``). A tier whose
  annual price exceeds Apple's $1,000 ceiling sells a six-month term in the
  stores instead of annual, at the web's six-month price (D-14); Elite Barn
  fits no six-month price and sells monthly only in the stores;
- the mapping from a store product id back to a plan code and cycle;
- the ``subscriptions`` row a store purchase produces, provider-neutral in the
  Phase 15R sense (``billing_provider`` apple or google, ``purchase_platform``
  ios or android) and carrying no raw store transaction identifier, only a
  short hash for correlation;
- the one-active-subscription rule: an account holds one active subscription
  from one source at a time, and the source that sold it manages it. A Stripe
  checkout for an account with an active store subscription, or a store
  purchase for an account with an active Stripe subscription, is a
  ``subscription_source_conflict``.

The RevenueCat webhook receiver (slice 2), the shell purchase flow (slice 4),
and the admin surfaces (slice 5) build on this; the free and manual rows the
web already writes are untouched.
"""
from __future__ import annotations

import hashlib
from datetime import datetime, timezone
from typing import Any, Dict, Mapping, Optional

from core.billing_provisioning import (
    BILLING_CYCLES,
    PLAN_CATALOG,
    plan_billing_cycles,
    plan_price_cents,
    plan_store_billing_cycles,
)
from core.entitlements import (
    normalize_plan_code,
    normalize_subscription_status,
    plan_by_code,
)

DECISION = "FD-2026-09-11-03"
PILOT_DECISION = "FD-2026-09-11-04"

# The two stores, and how each maps onto the Phase 15R provider and platform
# vocabulary (core/entitlements.py PAYMENT_PROVIDERS / PURCHASE_PLATFORMS).
STORE_APP_STORE = "app_store"
STORE_PLAY = "play"
STORES = (STORE_APP_STORE, STORE_PLAY)
STORE_PROVIDER = {STORE_APP_STORE: "apple", STORE_PLAY: "google"}
STORE_PLATFORM = {STORE_APP_STORE: "ios", STORE_PLAY: "android"}
PROVIDER_STORE = {provider: store for store, provider in STORE_PROVIDER.items()}
STORE_PROVIDERS = tuple(STORE_PROVIDER.values())          # ("apple", "google")

# Sandbox during the pilot, production from the public release (FD-2026-09-11-04).
STORE_ENV_SANDBOX = "sandbox"
STORE_ENV_PRODUCTION = "production"
STORE_ENVIRONMENTS = (STORE_ENV_SANDBOX, STORE_ENV_PRODUCTION)

# BILLING_CYCLES is the catalog's ("monthly", "six_month", "annual"); the
# product id suffix is the cycle name, so RevenueCat's ``$rc_six_month``
# package attaches ``com.equinesync.app.<tier>.six_month``.
STORE_PRODUCT_PREFIX = "com.equinesync.app"

# Enterprise and Community Program have no fixed price; a store product needs
# one, so they stay by contract on the web. Free tiers are never sold.
CONTRACT_ONLY_PLAN_CODES = frozenset(
    plan["tier_code"] for plan in PLAN_CATALOG if plan.get("contact_sales")
)
STORE_PURCHASABLE_PLAN_CODES = tuple(
    plan["tier_code"] for plan in PLAN_CATALOG
    if plan.get("stripe_provisioned") and not plan.get("contact_sales")
)

# Who manages a subscription is the source that sold it.
MANAGED_PROVIDERS = frozenset({"stripe", *STORE_PROVIDERS})
MANAGE_THROUGH = {
    "stripe": "web billing (Stripe)",
    "apple": "the App Store",
    "google": "Google Play",
}
SOURCE_CONFLICT_CODE = "subscription_source_conflict"

TRANSACTION_HASH_LENGTH = 16


def priced_billing_cycles(plan_code: str) -> tuple[str, ...]:
    """The cycles a tier prices on the web (the cycles a store product id may carry)."""
    return plan_billing_cycles(plan_by_code(plan_code))


def store_billing_cycles(plan_code: str) -> tuple[str, ...]:
    """The cycles the stores sell for a tier (the products the founder creates)."""
    return plan_store_billing_cycles(plan_by_code(plan_code))


def store_product_id(plan_code: str, cycle: str) -> str:
    """The store product id for a priced tier and cycle; the same on both stores.

    Any cycle the tier prices on the web has an id, including a cycle the
    stores do not currently sell (Elite Barn annual exists in App Store
    Connect unpriced; if Apple later enables the price point the id is
    already the right one). ``store_product_catalog`` lists only what is sold.
    """
    code = normalize_plan_code(plan_code)
    if code not in STORE_PURCHASABLE_PLAN_CODES:
        raise ValueError(f"{plan_code!r} is not sold in the stores")
    if cycle not in BILLING_CYCLES:
        raise ValueError(f"unknown billing cycle {cycle!r}")
    if cycle not in priced_billing_cycles(code):
        raise ValueError(f"{plan_code!r} has no {cycle} price")
    return f"{STORE_PRODUCT_PREFIX}.{code}.{cycle}"


def parse_store_product_id(product_id: str) -> tuple[str, str]:
    """Return ``(plan_code, cycle)`` for a store product id, or raise ValueError.

    Tolerant on the inbound side: a product for any cycle the tier prices on
    the web resolves, whether or not the stores list it today, so a paid
    purchase is never dropped as ``unknown_product``.
    """
    raw = (product_id or "").strip()
    prefix = STORE_PRODUCT_PREFIX + "."
    if not raw.startswith(prefix):
        raise ValueError(f"not an EquineSync store product: {product_id!r}")
    rest = raw[len(prefix):]
    code, sep, cycle = rest.rpartition(".")
    if not sep or cycle not in BILLING_CYCLES:
        raise ValueError(f"store product without a billing cycle: {product_id!r}")
    code = normalize_plan_code(code)
    if code not in STORE_PURCHASABLE_PLAN_CODES:
        raise ValueError(f"store product for a tier that is not sold in the stores: {product_id!r}")
    if cycle not in priced_billing_cycles(code):
        raise ValueError(f"store product for a cycle the tier does not price: {product_id!r}")
    return code, cycle


def store_amount_cents(plan_code: str, cycle: str) -> Optional[int]:
    """Web parity: the store price is the catalogue price for the cycle."""
    return plan_price_cents(plan_by_code(plan_code), cycle)


def store_product_catalog() -> list[Dict[str, Any]]:
    """Every store product: what the founder creates on both consoles.

    One row per priced tier and cycle the stores sell: monthly and annual
    for most tiers; monthly and six-month for Advanced Barn and Trainer +
    Lesson Program (50); monthly only for Elite Barn (D-14).
    """
    rows = []
    for code in STORE_PURCHASABLE_PLAN_CODES:
        plan = plan_by_code(code)
        for cycle in store_billing_cycles(code):
            rows.append({
                "plan_code": code,
                "display_name": plan.get("name"),
                "billing_cycle": cycle,
                "product_id": store_product_id(code, cycle),
                "amount_cents": store_amount_cents(code, cycle),
                "stores": list(STORES),
            })
    return rows


def transaction_hash(raw_transaction_id: Optional[str]) -> Optional[str]:
    """A short, stable hash of a store transaction id. The raw id is never
    stored or echoed (FD-2026-09-11-04: evidence never carries store
    transaction identifiers); the hash is enough to correlate renewals."""
    value = (raw_transaction_id or "").strip()
    if not value:
        return None
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:TRANSACTION_HASH_LENGTH]


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def store_subscription_row_id(account_id: str) -> str:
    """One store subscription row per account; renewals and product changes
    update it in place (the audit log carries the history)."""
    return f"store_{account_id}"


def subscription_row_from_store_purchase(
    *,
    account_id: str,
    owner_user_id: Optional[str],
    store: str,
    product_id: str,
    status: str,
    environment: str,
    current_period_start: Optional[str] = None,
    current_period_end: Optional[str] = None,
    cancel_at_period_end: bool = False,
    raw_transaction_id: Optional[str] = None,
    now: Optional[str] = None,
) -> Dict[str, Any]:
    """The ``subscriptions`` row for a store purchase, renewal, or change.

    Provider-neutral in the Phase 15R shape: ``billing_provider`` and
    ``purchase_platform`` follow the store, the plan comes from the product id,
    the amount is the parity price, ``entitlements_snapshot`` is the plan's
    feature limits, and every Stripe field is None so the partial unique index
    on ``stripe_subscription_id`` and the Stripe-only code paths ignore it.
    """
    if store not in STORES:
        raise ValueError(f"unknown store {store!r}")
    if environment not in STORE_ENVIRONMENTS:
        raise ValueError(f"unknown store environment {environment!r}")
    plan_code, cycle = parse_store_product_id(product_id)
    plan = plan_by_code(plan_code)
    stamp = now or _now_iso()
    return {
        "id": store_subscription_row_id(account_id),
        "barn_id": account_id,
        "owner_user_id": owner_user_id,
        "plan_tier_code": plan_code,
        "status": normalize_subscription_status(status),
        "billing_provider": STORE_PROVIDER[store],
        "purchase_platform": STORE_PLATFORM[store],
        "store": store,
        "store_product_id": product_id,
        "store_environment": environment,
        "store_transaction_hash": transaction_hash(raw_transaction_id),
        "billing_cycle": cycle,
        "amount_cents": store_amount_cents(plan_code, cycle),
        "currency": "usd",
        "current_period_start": current_period_start,
        "current_period_end": current_period_end,
        "cancel_at_period_end": bool(cancel_at_period_end),
        "trial_end": None,
        "entitlements_snapshot": dict(plan.get("feature_limits") or {}),
        "stripe_customer_id": None,
        "stripe_subscription_id": None,
        "stripe_price_id": None,
        "pending_emails": [],
        "created_at": stamp,
        "updated_at": stamp,
        "last_event_at": stamp,
    }


def subscription_provider(sub: Mapping[str, Any] | None) -> str:
    """The provider of a subscription row, explicit or inferred the way the
    Phase 15R projections infer it."""
    if not sub:
        return "manual"
    explicit = (sub.get("billing_provider") or "").strip().lower()
    if explicit:
        return explicit
    if sub.get("stripe_subscription_id") or sub.get("stripe_customer_id"):
        return "stripe"
    store = (sub.get("store") or "").strip().lower()
    if store in STORE_PROVIDER:
        return STORE_PROVIDER[store]
    if sub.get("apple_original_transaction_id") or sub.get("apple_product_id"):
        return "apple"
    return "manual"


def is_active(sub: Mapping[str, Any] | None) -> bool:
    """Whether the row grants its plan now: its status, and its free period's end if it has one (PR C,
    core/entitlements.is_entitlement_active_row)."""
    from core.entitlements import is_entitlement_active_row
    return bool(sub) and is_entitlement_active_row({**sub, "subscription_status": None})   # the row's own status


def active_source_conflict(existing: Mapping[str, Any] | None, incoming_provider: str) -> Optional[Dict[str, Any]]:
    """The one-active-subscription rule.

    Returns None when ``incoming_provider`` may sell to this account, or a
    conflict record when the account already holds an active subscription
    from a different managed source. Manual, comped, and free rows never
    conflict: any source may replace them. A cancelled or expired row never
    conflicts either.
    """
    incoming = (incoming_provider or "").strip().lower()
    if incoming not in MANAGED_PROVIDERS:
        raise ValueError(f"{incoming_provider!r} is not a managed provider")
    if not is_active(existing):
        return None
    current = subscription_provider(existing)
    if current not in MANAGED_PROVIDERS or current == incoming:
        return None
    return {
        "code": SOURCE_CONFLICT_CODE,
        "active_provider": current,
        "active_plan_code": normalize_plan_code(existing.get("plan_tier_code") or existing.get("plan_code")),
        "requested_provider": incoming,
        "manage_through": MANAGE_THROUGH[current],
        "message": (
            f"This account already has an active subscription through {MANAGE_THROUGH[current]}. "
            f"Change or cancel it there before subscribing through {MANAGE_THROUGH[incoming]}."
        ),
    }


class SubscriptionSourceConflict(Exception):
    """Raised by ``assert_no_active_source_conflict``; routes answer 409."""

    def __init__(self, detail: Dict[str, Any]):
        super().__init__(detail.get("message") or SOURCE_CONFLICT_CODE)
        self.detail = detail


async def current_subscription_for_barn(db, barn: Mapping[str, Any] | None) -> Optional[Dict[str, Any]]:
    """The subscription row the barn points at, or None."""
    sub_id = (barn or {}).get("subscription_id")
    if not sub_id:
        return None
    return await db.subscriptions.find_one({"id": sub_id}, {"_id": 0})


async def assert_no_active_source_conflict(db, barn: Mapping[str, Any] | None, incoming_provider: str) -> None:
    existing = await current_subscription_for_barn(db, barn)
    conflict = active_source_conflict(existing, incoming_provider)
    if conflict:
        raise SubscriptionSourceConflict(conflict)


def is_store_subscription(sub: Mapping[str, Any] | None) -> bool:
    return subscription_provider(sub) in STORE_PROVIDERS


def manage_through_for(sub: Mapping[str, Any] | None) -> str:
    return MANAGE_THROUGH.get(subscription_provider(sub), "EquineSync")

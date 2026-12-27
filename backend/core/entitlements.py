"""Provider-neutral entitlement helpers for Phase 15R-A.

This module intentionally does not create checkout sessions, validate Apple
receipts, process Stripe webhooks, or write database rows. It defines the
canonical plan-code and limit vocabulary that future Stripe/Apple billing
adapters can plug into without changing app-facing entitlement shapes.
"""
from __future__ import annotations

import logging
from copy import deepcopy
from typing import Any, Mapping

from core.billing_provisioning import (
    PLAN_CATALOG, PLAN_ORDER, plan_billing_cycles, plan_name, plan_store_billing_cycles,
)


logger = logging.getLogger(__name__)

CANONICAL_PLAN_CODES = tuple(tier["tier_code"] for tier in PLAN_CATALOG)

PLAN_CODE_ALIASES = {
    "starter": "starter_barn",
    "professional": "advanced_barn",
    "trainer_no_lessons": "trainer_no_lesson",
    "trainer_lessons_15": "trainer_lesson_15",
    "trainer_lessons_50": "trainer_lesson_50",
}

LEGACY_PLAN_CODE_ALIASES = {
    "starter",
    "professional",
}

LIMIT_FIELDS = (
    "horse_limit",
    "staff_limit",
    "owner_manager_limit",
    "lesson_participant_limit",
)

USAGE_COUNTERS = (
    "active_horses",
    "staff_seats",
    "owner_manager_seats",
    "lesson_participants",
)

# FD-2026-09-11-03: store subscriptions on both platforms. "apple" is the App
# Store, "google" is Google Play; RevenueCat is the transport, not a provider.
PAYMENT_PROVIDERS = ("stripe", "apple", "google", "manual", "comped")
PURCHASE_PLATFORMS = ("web", "ios", "android", "admin")
STORE_PROVIDER_PLATFORMS = {"apple": "ios", "google": "android"}

INVITED_OWNER_PLAN_CODE = "free"
DEFAULT_BILLING_PROVIDER = "manual"
DEFAULT_PURCHASE_PLATFORM = "admin"
ENTITLEMENT_ACTIVE_STATUSES = ("active", "trialing", "past_due")
# A free period's end on its row (core/free_periods.FIELD; named here, as core/subscription_records names it).
FREE_PERIOD_END = "free_period_ends_at"
INACTIVE_ENTITLEMENT_FALLBACK_PLAN_CODE = INVITED_OWNER_PLAN_CODE


def normalize_subscription_status(value: str | None) -> str:
    """Normalize subscription status spellings used across Stripe/legacy rows."""
    raw = (value or "active").strip().lower()
    if raw == "cancelled":
        return "canceled"
    return raw


def is_entitlement_active_status(value: str | None) -> bool:
    """Whether a subscription status should grant paid-plan limits."""
    return normalize_subscription_status(value) in ENTITLEMENT_ACTIVE_STATUSES


def is_entitlement_active_row(row: Mapping[str, Any] | None) -> bool:
    """Whether a subscription row grants its plan now: its status is an active one, and its free period, if it has one,
    is still in force (core/free_periods.in_force: a row without an end is in force). A status cannot carry an end, so
    every reader that judges a barn or trainer plan asks the row (PR C, the lead on #1670, 7797977380). Reads the
    status as a subscription row or an account record names it."""
    if not row:
        return False
    from core import free_periods   # a leaf: no import cycle
    status = row.get("subscription_status") or row.get("status")
    return is_entitlement_active_status(status) and free_periods.in_force(row, free_periods.now())


def limits_in_force(stored: Mapping[str, Any] | None) -> Mapping[str, Any] | None:
    """A stored ``account_usage_limits`` row as it stands now. It is written when its subscription row changes, never
    when the clock passes a free period's end, so a reader asks at read time whether the free period has ended (its
    ``current_period_end``, below): once it has, the free plan's limits are read in its place. Any other row is as
    stored.

    The row is one per account, written with ``$set``, and a worker from before the account shapes carried
    ``free_period_ends_at`` writes a shape without that key. While old and new workers overlap, such a worker can set
    another plan over a free period's row, or move the free period's end, and leave the old end behind. So the end is
    read where every writer keeps it current:
    - Only a comp's row lapses (a free period is a comp row, core/free_periods.py); a paid plan's is as stored.
    - It lapses at its ``current_period_end``. Every free-period write sets it with the end (the grant and the move,
      routes/admin_billing_actions.py), and the older shape carries it. So an end moved by an older worker lapses at
      the end it was moved to, later or earlier than the old one, and an open-ended comp set over the row
      (comped_plans.comp_row: ``current_period_end`` none) never lapses.
    - One that is set but cannot be read counts as passed, and is logged: free_periods.in_force's rule for the end.
      Only the routes write it, as free_periods.stored writes it, so any other value (text, an empty string, a stored
      datetime) is damage.
    - Once lapsed, the row is the free plan's, without asking ``free_period_ends_at`` again: moved earlier, the old end
      on the row is still ahead. The answer keeps that old end as stored, so it is read, never fed back into
      subscription_to_account_limits_shape without ``granted=False``."""
    if not stored or not stored.get(FREE_PERIOD_END):
        return stored
    from core import free_periods
    from core.comped_plans import PROVIDER as COMPED
    if stored.get("billing_provider") != COMPED:
        return stored
    raw = stored.get("current_period_end")
    if raw is None:
        return stored
    end = free_periods.parse_end(raw)
    if end is None:
        logger.error("entitlements: the current_period_end on %s's stored limits cannot be read (%r); read as passed",
                     stored.get("account_id"), raw)
    elif free_periods.now() < end:
        return stored
    return subscription_to_account_limits_shape(subscription=stored, account_id=stored.get("account_id"), granted=False)


def is_user_row_status_active(value: str | None) -> bool:
    """Whether a status on a *user row* grants a paid plan. Unlike a ``subscriptions`` row, whose missing status has
    always read "active" (``normalize_subscription_status``, which the subscription readers rely on), a user row
    grants only on a recorded status: a row with a paid plan code and no status is not paid (lead, 13 Nov 2026,
    after a production count found no row it turns off)."""
    return bool(str(value or "").strip()) and is_entitlement_active_status(value)


def normalize_plan_code(value: str | None) -> str:
    """Return the canonical plan_code for a legacy tier/lookup code."""
    raw = (value or "").strip().lower()
    return PLAN_CODE_ALIASES.get(raw, raw)


def assert_known_plan_code(value: str | None) -> str:
    """Normalize a plan code and fail fast when it is not in the catalog."""
    code = normalize_plan_code(value)
    if code not in CANONICAL_PLAN_CODES:
        raise ValueError(f"Unknown plan_code: {value!r}")
    return code


def plan_by_code(plan_code: str | None) -> dict[str, Any]:
    """A copy of the catalog's plan, named as the app names it (billing_provisioning.plan_name: PR G's plan_names)."""
    code = assert_known_plan_code(plan_code)
    for plan in PLAN_CATALOG:
        if plan["tier_code"] == code:
            return {**deepcopy(plan), "name": plan_name(plan)}
    raise ValueError(f"Unknown plan_code: {plan_code!r}")


def _limit_value(feature_limits: Mapping[str, Any], key: str, default: Any = 0) -> Any:
    value = feature_limits.get(key, default)
    return value


def feature_limits_to_entitlement_limits(feature_limits: Mapping[str, Any] | None) -> dict[str, Any]:
    """Translate legacy Phase 15 feature_limits into Phase 15R limit names."""
    limits = feature_limits or {}
    return {
        "horse_limit": _limit_value(limits, "horses"),
        "staff_limit": _limit_value(limits, "staff_seats"),
        "owner_manager_limit": _limit_value(limits, "owner_manager_seats"),
        "lesson_participant_limit": _limit_value(limits, "lesson_participants"),
    }


def included_limits_for_plan(plan: Mapping[str, Any]) -> dict[str, Any]:
    limits = feature_limits_to_entitlement_limits(plan.get("feature_limits") or {})
    return {
        "included_horses": limits["horse_limit"],
        "included_staff": limits["staff_limit"],
        "included_owner_managers": limits["owner_manager_limit"],
        "included_lesson_participants": limits["lesson_participant_limit"],
    }


def customer_type_for_plan(plan_code: str | None) -> str:
    code = assert_known_plan_code(plan_code)
    if code == "free":
        return "invited_owner_portal"
    if code in {"service_provider_free", "service_provider_premium"}:
        return "service_provider"
    if code in {"individual_owner", "private_owner_plus"}:
        return "individual_owner"
    if code in {"starter_barn", "advanced_barn", "elite_barn"}:
        return "facility"
    if code in {"trainer_no_lesson", "trainer_lesson_15", "trainer_lesson_50"}:
        return "trainer"
    if code == "enterprise":
        return "enterprise"
    if code == "community_program":
        return "community"
    return "unknown"


def billing_channels_for_plan(plan: Mapping[str, Any]) -> list[str]:
    code = assert_known_plan_code(plan.get("tier_code") or plan.get("plan_code"))
    if code == INVITED_OWNER_PLAN_CODE:
        return ["manual"]
    if plan.get("contact_sales"):
        return ["manual", "comped"]
    if plan.get("stripe_provisioned"):
        # Stripe handles web purchases; every priced tier is also sold in the
        # App Store and Google Play at web parity (FD-2026-09-11-03).
        return ["stripe", "apple", "google"]
    return ["manual"]


def plan_to_subscription_plan_shape(plan: Mapping[str, Any]) -> dict[str, Any]:
    """Future `subscription_plans` row shape, derived from today's catalog.

    The legacy `tier_code` is kept as `legacy_tier_code` so Phase 15 callers can
    migrate gradually. Amounts remain cents, matching the current codebase.
    """
    code = assert_known_plan_code(plan.get("tier_code") or plan.get("plan_code"))
    included = included_limits_for_plan(plan)
    return {
        "plan_code": code,
        "legacy_tier_code": plan.get("tier_code") or code,
        "display_name": plan.get("name"),
        "customer_type": customer_type_for_plan(code),
        "billing_channels": billing_channels_for_plan(plan),
        "stripe_product_id": plan.get("stripe_product_id"),
        "stripe_monthly_price_id": plan.get("stripe_price_id_monthly"),
        "stripe_six_month_price_id": plan.get("stripe_price_id_six_month"),
        "stripe_annual_price_id": plan.get("stripe_price_id_annual"),
        # One product id per cycle the stores sell, identical on both stores
        # (core/store_subscriptions.py); None for a cycle the stores do not
        # sell for this tier (D-14: Elite Barn annual, most tiers' six-month).
        "store_monthly_product_id": _store_product_id_or_none(code, "monthly"),
        "store_six_month_product_id": _store_product_id_or_none(code, "six_month"),
        "store_annual_product_id": _store_product_id_or_none(code, "annual"),
        "apple_monthly_product_id": _store_product_id_or_none(code, "monthly"),
        "apple_six_month_product_id": _store_product_id_or_none(code, "six_month"),
        "apple_annual_product_id": _store_product_id_or_none(code, "annual"),
        "monthly_amount": plan.get("monthly_price_cents"),
        "six_month_amount": plan.get("six_month_price_cents"),
        "annual_amount": plan.get("annual_price_cents"),
        "billing_cycles": list(plan_billing_cycles(plan)),
        "store_billing_cycles": list(plan_store_billing_cycles(plan)),
        **included,
        "is_active": bool(plan.get("active", True)),
        "contact_sales": bool(plan.get("contact_sales")),
        "display_order": plan.get("display_order", PLAN_ORDER.get(code, 999)),
    }


def _store_product_id_or_none(plan_code: str, cycle: str) -> str | None:
    """Late import: core/store_subscriptions imports this module."""
    from core.store_subscriptions import STORE_PURCHASABLE_PLAN_CODES, store_billing_cycles, store_product_id
    if plan_code not in STORE_PURCHASABLE_PLAN_CODES or cycle not in store_billing_cycles(plan_code):
        return None
    return store_product_id(plan_code, cycle)


def catalog_subscription_plan_shapes() -> list[dict[str, Any]]:
    return [plan_to_subscription_plan_shape({**plan, "name": plan_name(plan)}) for plan in PLAN_CATALOG]


def empty_extra_quantities() -> dict[str, int]:
    return {
        "extra_horse_quantity": 0,
        "extra_staff_quantity": 0,
        "extra_owner_manager_quantity": 0,
        "extra_lesson_participant_quantity": 0,
    }


def derive_limits_from_plan_and_extras(
    plan: Mapping[str, Any],
    extras: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    limits = feature_limits_to_entitlement_limits(plan.get("feature_limits") or {})
    extra = {**empty_extra_quantities(), **(extras or {})}

    def add(limit_key: str, extra_key: str) -> Any:
        base = limits.get(limit_key)
        if base is None:
            return None
        return int(base or 0) + int(extra.get(extra_key) or 0)

    return {
        "horse_limit": add("horse_limit", "extra_horse_quantity"),
        "staff_limit": add("staff_limit", "extra_staff_quantity"),
        "owner_manager_limit": add("owner_manager_limit", "extra_owner_manager_quantity"),
        "lesson_participant_limit": add("lesson_participant_limit", "extra_lesson_participant_quantity"),
    }


def subscription_to_account_limits_shape(
    *,
    subscription: Mapping[str, Any] | None,
    plan: Mapping[str, Any] | None = None,
    account_id: str | None = None,
    granted: bool | None = None,
) -> dict[str, Any]:
    """Return the future account_subscription_limits response shape.

    This is a pure projection. It accepts today's Phase 15 subscription rows
    (`plan_tier_code`) and emits the future provider-neutral fields.

    ``granted``, when given, decides whether the row's plan is granted in place of asking the row: limits_in_force
    passes False for a free period's stored limits it has judged lapsed.
    """
    sub = subscription or {}
    original_code = normalize_plan_code(sub.get("plan_code") or sub.get("plan_tier_code") or "free")
    status = normalize_subscription_status(sub.get("subscription_status") or sub.get("status"))
    # The row, not its status alone: a free period whose end has passed falls back to the free plan's limits (PR C).
    if granted is None:
        granted = is_entitlement_active_row({**sub, "subscription_status": status})
    effective_code = (
        original_code
        if granted
        else INACTIVE_ENTITLEMENT_FALLBACK_PLAN_CODE
    )
    if plan is not None and normalize_plan_code(plan.get("tier_code") or plan.get("plan_code")) == effective_code:
        resolved_plan = deepcopy(plan)
    else:
        resolved_plan = plan_by_code(effective_code)
    extras = (
        {key: sub.get(key, 0) for key in empty_extra_quantities()}
        if granted
        else empty_extra_quantities()
    )
    limits = derive_limits_from_plan_and_extras(resolved_plan, extras)
    provider = sub.get("billing_provider") or (
        "stripe" if sub.get("stripe_subscription_id") or sub.get("stripe_customer_id") else DEFAULT_BILLING_PROVIDER
    )
    platform = sub.get("purchase_platform") or (
        "web" if provider == "stripe" else STORE_PROVIDER_PLATFORMS.get(provider, DEFAULT_PURCHASE_PLATFORM)
    )
    return {
        "account_id": account_id or sub.get("account_id") or sub.get("barn_id"),
        "plan_code": effective_code,
        **limits,
        **extras,
        "subscription_status": status,
        "billing_provider": provider,
        "purchase_platform": platform,
        "stripe_customer_id": sub.get("stripe_customer_id"),
        "stripe_subscription_id": sub.get("stripe_subscription_id"),
        "apple_original_transaction_id": sub.get("apple_original_transaction_id"),
        "apple_product_id": sub.get("apple_product_id"),
        "store": sub.get("store"),
        "store_product_id": sub.get("store_product_id"),
        "store_environment": sub.get("store_environment"),
        "store_transaction_hash": sub.get("store_transaction_hash"),
        "current_period_end": sub.get("current_period_end"),
        # Kept, so the stored limits can be asked at read time (limits_in_force); always a key, so a row without an end
        # clears an end stored earlier.
        FREE_PERIOD_END: sub.get(FREE_PERIOD_END),
        "last_verified_at": sub.get("last_verified_at"),
    }

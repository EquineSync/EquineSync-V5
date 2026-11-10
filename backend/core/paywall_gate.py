"""Payment before access for a self-serve horse owner.

Founder, 10 Nov 2026: "we need to collect payment info before access is granted". A horse owner who signed up on
the public sign-up page onto a paid owner plan, in their own private workspace, reaches the product only once that
workspace has an active, trialing or past-due subscription on a paid plan. Stripe Checkout's 14-day trial collects
the card, so a trialing subscription counts. Until then the product API answers 402 ``payment_required`` and the app
sends them to billing.

Lead's rulings, 10 Nov 2026 (from the founder's words):
- the horse-owner dunning carve-out (core.tenancy) is for paying customers who fall behind, not accounts that never
  paid;
- "free" (the Invited Horse Owner Portal) is never a self-serve choice; it is for owners a barn invites, so a "free"
  subscription does not count as paid here.

Paid status is read from the workspace's subscription only, never the user row: sign-up leaves the user row at
"pending_payment" and nothing moves it, and the legacy /membership/start-trial can set it to "trialing" with no card.

Never gated: platform roles (bypassed before this check), barn staff, invited owners, an owner whose barn is no longer
their own workspace, parents and guardians, limited trials, riders, providers, trainers and facility owners, and
legacy accounts with no sign-up source.

Emergency off switch: ``PAYWALL_GATE_DISABLED=1`` returns to the behaviour before this gate (no 402, and
/auth/me reports ``payment_required: false``), so a wrong refusal never needs a code change to undo.
"""
from __future__ import annotations

import os
from typing import Any, Dict, Mapping, Optional

from core.billing_provisioning import PLAN_CATALOG
from core.billing_workspace import personal_workspace_id
from core.limited_trial import is_limited_trial_account
from core.store_subscriptions import is_active

DISABLE_ENV = "PAYWALL_GATE_DISABLED"
STATUS_CODE = 402
DETAIL = {"code": "payment_required",
          "message": "Add a payment method to start using EquineSync. Your plan's free trial starts once you do."}

# The paid self-serve owner plans this gate covers: the plan the sign-up page records for a horse owner. An account
# recorded on "free" is not gated (older or invited-style accounts, and the server's default for a sign-up that names
# no plan); a self-serve owner who picks "free" at the plan step keeps their paid plan on the user row, and a "free"
# subscription never counts as paid, so they stay gated.
GATED_PLANS = frozenset({"individual_owner", "private_owner_plus"})
# A plan with no price and no Stripe product (as routes/subscriptions.py's LOCAL_FREE_TIERS reads the catalog).
FREE_PLANS = frozenset(
    tier["tier_code"] for tier in PLAN_CATALOG
    if not tier.get("stripe_provisioned") and not tier.get("contact_sales")
    and (tier.get("monthly_price_cents") or 0) == 0)


def disabled(env: Optional[Mapping[str, str]] = None) -> bool:
    value = ((env if env is not None else os.environ).get(DISABLE_ENV) or "").strip().lower()
    return value in ("1", "true", "yes", "on")


def applies_to(user: Optional[Dict[str, Any]]) -> bool:
    """Whether this account is a self-serve horse owner on a paid owner plan in their own workspace. Pure: no reads."""
    if not user or disabled():
        return False
    if (user.get("role") or "").strip().lower() != "horse_owner":
        return False
    if user.get("signup_source") != "marketplace" or user.get("workspace") != "private":
        return False
    if not user.get("id") or user.get("barn_id") != personal_workspace_id(user):
        return False
    plan = (user.get("subscription_plan_code") or user.get("membership_tier") or "").strip().lower()
    if plan not in GATED_PLANS:
        return False
    return not is_limited_trial_account(user)


async def has_paid(db, user: Dict[str, Any]) -> bool:
    """The workspace's subscription is in force on a paid plan. A subscription with no plan recorded counts as paid,
    so a paying customer is never refused over a missing field."""
    barn = await db.barns.find_one({"id": personal_workspace_id(user)}, {"_id": 0, "subscription_id": 1})
    sub_id = (barn or {}).get("subscription_id")
    if not sub_id:
        return False
    sub = await db.subscriptions.find_one({"id": sub_id}, {"_id": 0, "status": 1, "plan_tier_code": 1})
    if not is_active(sub):
        return False
    return (sub.get("plan_tier_code") or "").strip().lower() not in FREE_PLANS


async def payment_required(db, user: Optional[Dict[str, Any]]) -> bool:
    return applies_to(user) and not await has_paid(db, user)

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

Paid status is read from the workspace's subscriptions only, never the user row: sign-up leaves the user row at
"pending_payment" and nothing moves it, and the legacy /membership/start-trial can set it to "trialing" with no card.

Only a workspace that has never had a paid plan in force is refused. One that had one (a lapsed, cancelled or unpaid
Stripe subscription, an ended store purchase or comp) falls through to the dunning rules in core.tenancy, where a
horse owner keeps their data: the carve-out is for paying customers who fall behind.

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
from core.limited_trial import is_limited_trial_account, is_limited_trial_path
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
# Stripe statuses a subscription can hold without a paid plan ever having been in force: the first payment failed or
# never completed. Every other status (active, trialing, past_due, unpaid, canceled, paused, a store row's expired)
# comes after the plan was in force.
NEVER_IN_FORCE = frozenset({"incomplete", "incomplete_expired"})
SIGNUP_DETAIL = {"code": "plan_required",
                 "message": "Choose an owner plan to create your account. The free plan is for owners a barn invites."}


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


def refuses_free_signup(role: Optional[str], tier: Optional[str], enrollment_path: Optional[str]) -> bool:
    """A public sign-up naming a free plan for a horse owner (ruling (b)); a limited trial keeps its free plan."""
    if disabled() or (role or "").strip().lower() != "horse_owner":
        return False
    if (tier or "").strip().lower() not in FREE_PLANS:
        return False
    return not is_limited_trial_path(enrollment_path, "horse_owner")


async def _in_force(db, workspace_id: str) -> bool:
    barn = await db.barns.find_one({"id": workspace_id}, {"_id": 0, "subscription_id": 1})
    sub_id = (barn or {}).get("subscription_id")
    if not sub_id:
        return False
    sub = await db.subscriptions.find_one({"id": sub_id}, {"_id": 0, "status": 1, "plan_tier_code": 1})
    if not is_active(sub):
        return False
    return (sub.get("plan_tier_code") or "").strip().lower() not in FREE_PLANS


async def _was_in_force(db, workspace_id: str) -> bool:
    row = await db.subscriptions.find_one(
        {"barn_id": workspace_id, "status": {"$nin": [*sorted(NEVER_IN_FORCE), None, ""]},
         "plan_tier_code": {"$nin": sorted(FREE_PLANS)}},
        {"_id": 0, "id": 1})
    return row is not None


async def has_paid(db, user: Dict[str, Any]) -> bool:
    """The workspace has, or once had, a paid plan in force. A subscription with no plan recorded counts as paid, so a
    paying customer is never refused over a missing field."""
    workspace_id = personal_workspace_id(user)
    return await _in_force(db, workspace_id) or await _was_in_force(db, workspace_id)


async def payment_required(db, user: Optional[Dict[str, Any]]) -> bool:
    return applies_to(user) and not await has_paid(db, user)

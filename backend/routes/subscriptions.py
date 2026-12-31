"""routes/subscriptions.py — Phase 15.A/B facility-level Stripe Subscriptions.

15.A scope:
  - GET  /api/billing/plans               (public catalog from local `plans` collection)
  - GET  /api/billing/usage               (barn-scoped used/limit; non-blocking)
  - GET  /api/billing/addons              (safe add-on catalog; no Stripe IDs)
  - POST /api/subscriptions/checkout      (public paid tiers via Stripe Checkout)
  - POST /api/subscriptions/customer-portal
  - GET  /api/subscriptions/me

15.B scope:
  - POST /api/webhook/stripe-subscriptions — now dispatches to the full
    lifecycle pipeline (10 handler groups / 11 Stripe event types) in
    `subscriptions_webhook_handlers.py`. Status-gated idempotency model.
"""
from __future__ import annotations

import asyncio
import logging
import os
from datetime import datetime, timezone
from typing import Optional

import stripe
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel
from pymongo.errors import DuplicateKeyError

from core.billing_provisioning import ADDON_PRICE_CATALOG, BILLING_CYCLES, PLAN_CATALOG, PLAN_ORDER
from core.stripe_client import (
    construct_webhook_event,
    stripe_client,
    stripe_env_flag_enabled,
    stripe_key_mode,
    stripe_live_session_enabled,
    stripe_value,
)
from core.account_context import standalone_owner_membership_from_user
from core import billing_workspace
from core.entitlements import normalize_plan_code
from core import privileged_session
from core.permissions import has_platform_role, require
from core.store_subscriptions import (
    SubscriptionSourceConflict,
    assert_no_active_source_conflict,
    is_active,
    is_store_subscription,
    manage_through_for,
    subscription_provider,
)
from core.subscription_records import sync_account_subscription_records
from core.subscription_usage import (
    build_addon_suggestions,
    build_usage_entry,
    scrub_addon_catalog,
)

logger = logging.getLogger(__name__)


SUBSCRIBABLE_TIERS = {
    tier["tier_code"]
    for tier in PLAN_CATALOG
    if tier.get("stripe_provisioned")
}
LOCAL_FREE_TIERS = {
    tier["tier_code"]
    for tier in PLAN_CATALOG
    if not tier.get("stripe_provisioned")
    and not tier.get("contact_sales")
    and (tier.get("monthly_price_cents") or 0) == 0
}
CONTACT_SALES_TIERS = {
    tier["tier_code"]
    for tier in PLAN_CATALOG
    if tier.get("contact_sales")
}
SELF_SERVICE_ROLE_TIERS = {
    "individual_owner": {"horse_owner", "rider", "admin", "barn_manager"},
    "private_owner_plus": {"horse_owner", "rider", "admin", "barn_manager"},
    "service_provider_premium": {"service_provider", "veterinarian", "farrier", "admin", "barn_manager"},
    "trainer_no_lesson": {"trainer", "admin", "barn_manager"},
    "trainer_lesson_15": {"trainer", "admin", "barn_manager"},
    "trainer_lesson_50": {"trainer", "admin", "barn_manager"},
    "starter_barn": {"barn_owner", "admin", "barn_manager"},
    "advanced_barn": {"barn_owner", "admin", "barn_manager"},
    "elite_barn": {"barn_owner", "admin", "barn_manager"},
}
OWNER_BILLING_TIERS = {"individual_owner", "private_owner_plus"}
# A person's own plans: they bill that person's workspace whoever buys them,
# a manager included (core.billing_workspace). Barn tiers and the free tier
# bill the barn the buyer manages.
PERSONAL_TIERS = OWNER_BILLING_TIERS | {"trainer_no_lesson", "trainer_lesson_15", "trainer_lesson_50",
                                        "service_provider_premium", "service_provider_free"}
TRIAL_DAYS = 14


def trial_days_for(user: dict, tier: str, prior_sub_count: int, *, invited: Optional[bool] = None) -> Optional[int]:
    """The trial a checkout carries. A barn with any prior subscription gets
    none. FD-2026-09-28-38 decision 4: on the Provider plan, a provider who
    signed up on their own gets the 14 days; a provider who arrived through a
    barn's or owner's invite lands on invited access and upgrades with no trial.
    `invited` comes from `provider_was_invited`; a bare user row is checked for
    the marks invite acceptance leaves on it (`via_invite_id` on a user created
    by the invite; `invited_by_id` if ever stamped directly)."""
    if prior_sub_count > 0:
        return None
    if tier == "service_provider_premium":
        was_invited = invited if invited is not None else bool(user.get("via_invite_id") or user.get("invited_by_id"))
        if was_invited:
            return None
    return TRIAL_DAYS


# The indexes ``plans_ever_had`` is answered through, one for each side of its query; startup makes them
# (core/lifespan.py). Without them each Checkout walked every subscription three times.
PLANS_EVER_HAD_INDEXES = [[("barn_id", 1)], [("moved_from_account_id", 1)]]


def plans_ever_had_query(account_id: Optional[str]) -> dict:
    """The plans an account has had: filed under it now, or bought on it and moved to a barn since. core.barn_plan
    moves a barn plan bought before the barn existed to the barn its buyer creates, and the buyer's own account is
    left with no plan filed under it. It is still a plan that account has had: the trial is given once (founder,
    14 Nov 2026: "free trials occur only once"). Asked of the account a Checkout bills, so a barn is judged on its
    own history whoever buys for it."""
    return {"$or": [{"barn_id": account_id}, {"moved_from_account_id": account_id}]}


async def plans_ever_had(db, account_id: Optional[str]) -> int:
    """Every plan this account has had: the rows filed under it now, and the plans bought on it that moved to a barn
    (``plans_ever_had_query``). The trial is decided from this, and Checkout's two re-checks compare it again, so a plan
    stored for the account and then moved to a barn while one request waits on Stripe is still seen: the rows filed
    under the account would be back where they were (CodeRabbit on #1533, 16 Nov 2026).

    ONE read, so each plan is counted once wherever it is at that moment. As two reads, a plan that moved between
    them was counted on both sides, and the re-check then refused one honest request for nothing (the lead's reviewer
    on #1539). No account: none."""
    if not account_id:
        return 0
    return await db.subscriptions.count_documents(plans_ever_had_query(account_id))


class TrialEligibilityUnavailable(Exception):
    """The invite lookup that decides the Provider trial could not be read."""


async def provider_was_invited(db, user: dict) -> bool:
    """True when this user arrived through an invite: the user row created by
    invite acceptance carries `via_invite_id` (routes/invites.py), and the
    membership row written for either a new or an existing user carries
    `invited_by_id` (core/account_memberships.upsert_invite_membership).

    A lookup that fails raises TrialEligibilityUnavailable: an unreadable
    invite is not "not invited", which would hand an invited provider the
    self-signup trial (FD-2026-09-28-38, FF-35-R002)."""
    if user.get("via_invite_id") or user.get("invited_by_id"):
        return True
    try:
        row = await db.account_memberships.find_one(
            {"user_id": user.get("id"), "invited_by_id": {"$exists": True, "$ne": None}}, {"_id": 0, "id": 1})
    except Exception as exc:
        raise TrialEligibilityUnavailable(type(exc).__name__) from exc
    return bool(row)

# Platform roles that may open a live-money Stripe session. The same triple the
# admin billing actions use (`routes/admin_billing_actions.py`): the founder's
# super_admin counts as billing authority, not only a dedicated billing_admin.
_BILLING_PLATFORM_ROLES = ("super_admin", "platform_admin", "billing_admin")
BILLABLE_STAFF_ROLES = ["trainer", "groom", "working_student", "veterinarian", "farrier"]
BILLABLE_OWNER_MANAGER_ROLES = ["admin", "barn_manager", "barn_owner"]


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _is_production() -> bool:
    return (os.environ.get("APP_ENV") or "development").lower() == "production"


class CheckoutBody(BaseModel):
    plan_tier_code: str
    billing_cycle: str                # "monthly" | "six_month" | "annual" (core.billing_provisioning.BILLING_CYCLES)
    origin_url: str                   # frontend origin for success/cancel URLs
    # The trial the page told the person this Checkout carries (the pay card's "You are not charged today"); the
    # request is refused if that is no longer so. Omitted by callers that told the person nothing.
    expected_trial_days: Optional[int] = None


# While a Stripe-billed paid plan is in force on the account, checkout starts no second one (lead, 14 Nov 2026).
# Before this, "Change Plan" opened a new Checkout, the webhook pointed the account at the new subscription, and
# nothing ended the first: both billed, and the app stopped showing the first. How a change of plan should work is
# the founder's (item 21x: Stripe's portal, 14 Nov 2026), but whether the portal offers a change of plan is a Dashboard
# setting nobody has confirmed, so these words say only what is true of today's code: a change of plan goes to
# support. THE ONE SENTENCE: the My Membership page shows the same words (frontend/src/lib/subscriptionBilling.js,
# PLAN_IN_FORCE_NOTE), and tests/test_checkout_one_in_flight.py holds the two equal. Change both together.
PLAN_IN_FORCE = {
    "code": "plan_already_in_force",
    # It names the page by its own title ("My Membership", /billing/subscription; "the Billing page" is another page,
    # /billing), and it is true where no Manage in Stripe button is shown: inside the native app, and for an account
    # that has lost its pointer to the plan (independent review, 15 Nov 2026).
    "message": "This account already has a plan, so a second one cannot be started here. To cancel it, use Manage "
               "in Stripe on the My Membership page. If that button is not shown, or to change to a different plan, "
               "contact support@equine-sync.com.",
}
# What the page said this Checkout does today is no longer so (another tab completed a trial Checkout since it loaded).
TERMS_CHANGED = {
    "code": "checkout_terms_changed",
    "message": "What you pay today for this plan has changed since this page loaded. The page now shows what "
               "applies. Check it and press again.",
}


async def _stripe_plan_in_force(db, account_id: Optional[str]) -> bool:
    """Whether a Stripe-billed paid plan is in force on the account: active, trialing or past due. One set to end
    at the period's end is still in force until it ends. Read from the account's subscription rows, not only the
    one it points at: a plan in force that the account has lost its pointer to must not be sold beside either."""
    if not account_id:
        return False
    # Every row: an account with a long history of ended plans must not hide the one in force (CodeRabbit, 15 Nov
    # 2026; the same fault #1466 fixed in the move).
    rows = await db.subscriptions.find({"barn_id": account_id}, {"_id": 0}).to_list(length=None)
    return any(stripe_plan_row_in_force(row) for row in rows)


def stripe_plan_row_in_force(row: Optional[dict]) -> bool:
    """One stored row is a Stripe-billed paid plan in force: the question ``_stripe_plan_in_force`` asks of each of
    an account's rows, and the one the two-plans alert asks of every row."""
    from core import paywall_gate
    return bool(row and row.get("stripe_subscription_id") and subscription_provider(row) == "stripe" and is_active(row)
                and normalize_plan_code(row.get("plan_tier_code")) not in paywall_gate.FREE_PLANS)


def _stored_when(row: dict) -> str:
    """When a row was stored, as text that sorts by time whether it was written as ISO text or as a date."""
    stamp = row.get("created_at")
    return stamp.isoformat() if hasattr(stamp, "isoformat") else str(stamp or "")


# What the two-plans alert reads: the rows stored in force that carry a Stripe id. core/lifespan.py makes the index
# these keys are served by (TWO_PLANS_INDEX), so a load of the alerts reads the Stripe plans in force and no other
# row: not the ended ones, and not the free, manual, comped-without-Stripe or store rows (lead and independent
# review, 15 Nov 2026). A row with no status, or an empty one, is read (checkout reads both as active); a status
# spelt another way than Stripe sends it is not.
TWO_PLANS_QUERY = {"status": {"$in": ["active", "trialing", "past_due", None, ""]},
                   "stripe_subscription_id": {"$nin": [None, ""]}}
TWO_PLANS_INDEX = [("status", 1), ("stripe_subscription_id", 1), ("barn_id", 1)]


def _kept_barn_plan_still_billing(row: Optional[dict]) -> bool:
    """One stored row is a barn's plan that Stripe will bill again: what "kept, and still billing a departed
    person's card" needs before anyone is told so (lead's review, 16 Nov 2026). A Stripe-billed paid plan in force;
    a BARN plan (``core.barn_plan.BARN_TIERS``, the only kind the webhook keeps: a manager's own plan that sits on a
    facility is theirs); not one set to end with no further charge (``ends_without_another_charge``, the rule
    account deletion itself lets a buyer through by: a past-due plan, and one whose end date is after the paid
    period, are still billed); and not one whose cancel Stripe did not confirm (being ended, the other alert's).

    Judged from the stored row, as Stripe's last event wrote it (deletion itself reads Stripe). Events can be stored
    out of order, so a plan set to end and then renewed can read as ending until its next event, the renewal's
    among them, rewrites the row; it is listed from then (independent review, 16 Nov 2026)."""
    from core import barn_plan
    from core.account_lifecycle import ends_without_another_charge
    return bool(stripe_plan_row_in_force(row)
                and normalize_plan_code(row.get("plan_tier_code")) in barn_plan.BARN_TIERS
                and not ends_without_another_charge(row)
                and not row.get("owner_deleted_cancel_failed_at"))


async def plan_buyer_is_deleted(db, row: Optional[dict]) -> bool:
    """Whether a barn plan in force that Stripe will bill again (``_kept_barn_plan_still_billing``) names, as its
    buyer, an account that has been deleted."""
    owner = (row or {}).get("owner_user_id")
    if not isinstance(owner, str) or not owner or not _kept_barn_plan_still_billing(row):
        return False
    return bool(await db.users.find_one({"id": owner, "account_status": "deleted"}, {"_id": 1}))


async def barn_plans_whose_buyer_is_deleted(db, *, limit: int = 500) -> list:
    """Barns whose Stripe-billed paid plan in force names, as its buyer, an account that has been deleted. The plan
    stays with the barn (founder, 14 Nov 2026: "21g Keep Barn Plan") and keeps billing the card that person entered;
    nothing is cancelled automatically (founder's "21g Alert only"), so support is told.

    Read from the rows as they are (lead's ruling, 15 Nov 2026), not from a mark an event wrote: it covers a plan
    the webhook kept, a buyer deleted by any route afterwards, and a replayed event (one entry by construction),
    and it ends by itself when the buyer on the row is a living account or the plan ends. A person's own plan is
    not listed (the plan's account is the buyer's own workspace, or a person's own account row): the deletion ends
    those. ``has_manager`` says whether the barn has a current management account left: with none, nobody there
    can open the barn's billing. Oldest deletion first; ``limit`` barns at most. A row of another shape is passed
    over, never raised on: the admin alerts read every row through this. A plan the handlers tried to end and
    Stripe did not confirm (``owner_deleted_cancel_failed_at``) is not listed: it is not kept, its cancel is
    retried, and ``deleted_owner_payment`` already lists it as critical. Nor is a plan of another kind than a
    barn's, or a plan set to end with no further charge: the alert says "still billing", and that one is not
    (``_kept_barn_plan_still_billing``; the fields it reads are in the projection).

    The read is ``TWO_PLANS_QUERY`` over its index, as the two-plans alert's is, then one read of the buyers."""
    from core.barn_members import member_ids
    from core.barn_scope import BARN_MANAGEMENT_ROLES
    rows, read = [], 0
    cursor = db.subscriptions.find(
        TWO_PLANS_QUERY,
        {"_id": 1, "barn_id": 1, "owner_user_id": 1, "status": 1, "plan_tier_code": 1, "billing_provider": 1,
         "stripe_subscription_id": 1, "store": 1, "created_at": 1, "owner_deleted_cancel_failed_at": 1,
         "cancel_at_period_end": 1, "cancel_at": 1, "current_period_end": 1},
    ).sort("created_at", -1)
    async for row in cursor:
        read += 1
        if read > 100_000:     # a bound on the walk itself, as in the two-plans read
            break
        try:
            counts = (isinstance(row.get("barn_id"), str) and bool(row["barn_id"])
                      and isinstance(row.get("owner_user_id"), str) and bool(row["owner_user_id"])
                      and _kept_barn_plan_still_billing(row)
                      and row["barn_id"] != billing_workspace.personal_workspace_id({"id": row["owner_user_id"]}))
        except Exception:
            counts = False
        if counts:
            rows.append(row)
    buyers = sorted({row["owner_user_id"] for row in rows})
    deleted: dict = {}
    for start in range(0, len(buyers), 500):
        async for person in db.users.find({"id": {"$in": buyers[start:start + 500]}, "account_status": "deleted"},
                                          {"_id": 0, "id": 1, "deleted_at": 1}):
            deleted[person["id"]] = person.get("deleted_at")
    found = []
    for row in rows:
        if row["owner_user_id"] not in deleted:
            continue
        barn = await db.barns.find_one({"id": row["barn_id"]},
                                       {"_id": 0, "id": 1, "billing_scope": 1, "account_type": 1})
        if not barn or billing_workspace.is_personal_row(barn):
            continue
        since = deleted[row["owner_user_id"]]
        found.append({"row_id": row["_id"], "account_id": row["barn_id"],
                      "since": since if isinstance(since, str) and since else _stored_when(row),
                      "has_manager": bool(await member_ids(db, row["barn_id"], BARN_MANAGEMENT_ROLES))})
    found.sort(key=lambda entry: entry["since"])
    return found[:limit]


async def accounts_with_two_plans_in_force(db, *, limit: int = 500) -> list:
    """Accounts with two or more Stripe-billed paid plans in force at once: both bill, and the app shows one (the
    account points at whichever was stored last). Checkout refuses a second plan and a plan that lands expires the
    account's other sessions, but two sessions paid within seconds still store two plans (the lead's money review of
    #1514, 15 Nov 2026). Nothing is cancelled here or anywhere automatically: support decides (founder's 21g).

    Read from the rows as they are, by the question checkout asks of each, not from a mark written when the second
    plan was stored: two events handled in the same instant each see no plan in force, so a mark would miss the
    very case, and plans stored before this was written carry none. Oldest first by when the second plan was
    stored; ``limit`` accounts at most. One row of another shape (an import, a hand edit) is passed over, never
    raised on: the admin alerts read every row through this.

    The read is ``TWO_PLANS_QUERY`` over its index, newest first: were the bound on the walk ever reached, the
    plans left unread would be the oldest, and two plans stored seconds apart are among the newest."""
    by_account: dict = {}
    cursor = db.subscriptions.find(
        TWO_PLANS_QUERY,
        {"_id": 1, "barn_id": 1, "status": 1, "plan_tier_code": 1, "billing_provider": 1, "stripe_subscription_id": 1,
         "stripe_customer_id": 1, "store": 1, "created_at": 1},
    ).sort("created_at", -1)
    read = 0
    async for row in cursor:
        read += 1
        if read > 100_000:     # a bound on the walk itself, many times every plan in force there is
            break
        try:
            counts = isinstance(row.get("barn_id"), str) and bool(row["barn_id"]) and stripe_plan_row_in_force(row)
        except Exception:
            counts = False
        if counts:
            by_account.setdefault(row["barn_id"], []).append(row)
    found = []
    for account_id, rows in by_account.items():
        if len(rows) < 2:
            continue
        # Oldest first. A time stored as a date and one stored as text are compared as the same text.
        rows.sort(key=_stored_when)
        stamps = [_stored_when(row) for row in rows]
        found.append({"account_id": account_id, "count": len(rows), "row_ids": [row["_id"] for row in rows],
                      "since": stamps[1] or None, "latest": stamps[-1] or None})
    found.sort(key=lambda item: item["since"] or "")
    return found[:limit]


async def _tiers_a_plan_in_force_refuses(db, user: dict, known: Optional[dict] = None) -> list:
    """The tiers for which POST /subscriptions/checkout would answer PLAN_IN_FORCE to this person. A tier bills one
    account (``_billing_workspace_id``, the resolver checkout itself uses): a barn tier bills the barn a manager
    manages, a personal tier bills the buyer's own workspace, a manager's included. So a manager's plan grid sells for
    two accounts, and one answer for "the account" cannot be right for both (independent review, 15 Nov 2026). At
    most two accounts are read; ``known`` carries answers the caller already has, so none is read twice."""
    asked, refused = dict(known or {}), []
    for tier in sorted(SUBSCRIBABLE_TIERS):
        account_id = _billing_workspace_id(user, tier)
        if account_id not in asked:
            asked[account_id] = await _stripe_plan_in_force(db, account_id)
        if asked[account_id]:
            refused.append(tier)
    return refused


class PortalBody(BaseModel):
    origin_url: Optional[str] = None  # where Stripe should send the user back
    scope: Optional[str] = None       # "own": a manager's own plan, not the barn's (_billing_account)


class FeeCheckoutBody(BaseModel):
    origin_url: str                   # frontend origin for success/cancel URLs
    scope: Optional[str] = None       # "own": the fee on a manager's own plan, not the barn's (_billing_account)


def _plan_to_public(plan: dict) -> dict:
    return {
        "id": plan.get("id") or plan.get("tier_code"),
        "tier_code": plan["tier_code"],
        "name": plan["name"],
        "description": plan["description"],
        "monthly_price_cents": plan.get("monthly_price_cents"),
        # D-14: only the tiers whose annual price exceeds Apple's ceiling
        # carry a six-month price; every other tier answers None here.
        "six_month_price_cents": plan.get("six_month_price_cents"),
        "annual_price_cents": plan.get("annual_price_cents"),
        # The cycles the stores sell for this tier (the shell's picker shows
        # only these; the web shows every priced cycle with a Stripe Price).
        "store_billing_cycles": list(plan.get("store_billing_cycles") or []),
        "feature_limits": plan.get("feature_limits") or {},
        "overage": plan.get("overage") or {},
        "contact_sales": bool(plan.get("contact_sales")),
        "display_order": plan.get("display_order", PLAN_ORDER.get(plan["tier_code"], 999)),
        "has_monthly": bool(plan.get("stripe_price_id_monthly")),
        "has_six_month": bool(plan.get("stripe_price_id_six_month")),
        "has_annual": bool(plan.get("stripe_price_id_annual")),
    }


def _require_checkout_permission(user: dict, tier: str) -> None:
    allowed_roles = SELF_SERVICE_ROLE_TIERS.get(tier)
    role = ((user or {}).get("role") or "").strip().lower()
    if allowed_roles and role in allowed_roles:
        return
    # Preserve the original B2B safety default for unknown/future paid tiers.
    require(user, "barn:manage")


def _role(user: dict) -> str:
    return ((user or {}).get("role") or "").strip().lower()


def _uses_individual_owner_billing_workspace(user: dict, tier: Optional[str] = None) -> bool:
    """True when subscription billing should use the owner's personal account.

    Facility-attached owner visibility stays governed elsewhere. This only keeps
    Stripe customer/subscription records for self-paid owner plans away from the
    shared facility billing row.
    """
    if _role(user) != "horse_owner":
        return False
    return tier in OWNER_BILLING_TIERS or tier is None


def _uses_personal_billing_workspace(user: dict, tier: Optional[str] = None) -> bool:
    """A purchase (``tier`` given) by someone who does not manage their barn
    bills their own workspace, never the facility (core.billing_workspace).
    Read paths (no tier) keep the barn."""
    if _uses_individual_owner_billing_workspace(user, tier) or tier in PERSONAL_TIERS:
        return True
    return tier is not None and not billing_workspace.manages_own_barn(user)


def _billing_workspace_id(user: dict, tier: Optional[str] = None) -> str:
    if _uses_personal_billing_workspace(user, tier):
        return billing_workspace.personal_workspace_id(user)
    return user.get("barn_id")


def _personal_row_fields(user: dict) -> dict:
    return {"account_type": "individual_owner", "billing_scope": "standalone_individual_owner",
            "owner_user_id": user.get("id")}


async def _require_may_bill(db, user: dict, barn: dict) -> None:
    """Defence in depth: a checkout never writes onto a barn its buyer may not bill."""
    if not await billing_workspace.may_bill_barn(db, user, barn.get("id")):
        raise HTTPException(403, "Only barn management can change this barn's plan")


async def _resolve_barn(db, user, *, tier: Optional[str] = None) -> dict:
    """READ-ONLY barn lookup. Returns a barn row OR a synthesized read-only
    placeholder when no row exists yet. NEVER writes to the DB. Used by
    `/billing/usage` and `/subscriptions/me` per Codex finding #2.
    """
    barn_id = _billing_workspace_id(user, tier)
    if not barn_id:
        raise HTTPException(400, "User is not associated with a barn.")
    barn = await db.barns.find_one({"id": barn_id})
    if barn:
        return barn
    # In-memory placeholder — never persisted from a read path.
    placeholder = {"id": barn_id, "stripe_customer_id": None, "subscription_id": None}
    if barn_id == billing_workspace.personal_workspace_id(user):
        placeholder.update(_personal_row_fields(user))
    return placeholder


OWN_SCOPE = "own"
CUSTOMER_SHARED = {
    "code": "billing_customer_shared",
    "message": billing_workspace.CUSTOMER_SHARED_MESSAGE,
}
NO_OWN_PLAN = "You don't have a plan of your own to manage."
OWNER_UNCONFIRMED = {
    "code": "billing_owner_unconfirmed",
    "message": "This plan needs a review before it can be managed online. Contact EquineSync support.",
}
_OWNER_UNCONFIRMED_MARK = "_owner_unconfirmed"   # set on the resolved row in memory; never stored, never returned
# What GET /subscriptions/me returns of a subscription row: what the plan card and the apps read, and nothing else.
# A row also carries raw provider ids, the account and buyer ids, and who comped or voided a plan and why.
SUBSCRIPTION_VIEW_FIELDS = frozenset({
    "plan_tier_code", "status", "billing_cycle", "purchase_platform",
    "current_period_start", "current_period_end", "trial_start", "trial_end",
    "cancel_at_period_end", "cancel_at", "canceled_at",
    "amount_cents", "monthly_price_cents", "currency", "entitlements_snapshot",
    "store", "store_product_id", "created_at", "updated_at",
})


def _rider_age_unknown(user: dict) -> bool:
    """A rider account with no age on record. Judged on the person's own role, not the one they hold in the barn they
    are standing in: an owner with no age fields is an adult (the legacy rule) wherever they stand, and a rider with
    none is not served by standing somewhere as something else. The rule itself reads the home role (FF-02-R005)."""
    from routes.adulthood import rider_age_missing
    return rider_age_missing(user)


def _billing_scope(scope: Optional[str]) -> Optional[str]:
    """``"own"`` or nothing. Anything else is refused, so a mistyped scope never falls back to the barn."""
    if scope is None:
        return None
    if scope != OWN_SCOPE:
        raise HTTPException(422, {"code": "billing_scope_invalid", "message": 'scope must be "own" or left out.'})
    return OWN_SCOPE


async def _billing_account(db, user: dict, scope: Optional[str] = None) -> tuple:
    """The account a billing read or the Stripe portal resolves to: ``(row, subscription, own)``.

    FD-2026-10-02-43 item 5: the barn's plan, period, entitlements and seat counts are management's. So barn
    management gets the barn they manage, as before. Everyone else, and a manager who asks for ``scope="own"``, gets
    their own account and never the barn they are standing in (lead's ruling, 13 Nov 2026):

    * the row is their personal workspace, whose id is derived from the user id, never from ``barn_id``;
    * the subscription is the one that workspace points at, and only if it is billed to that workspace and its
      ``owner_user_id`` is the caller. Ownership alone is not enough: a manager who bought the barn's plan and was
      later made a trainer is still that row's ``owner_user_id``.
    * a row billed to that workspace whose ``owner_user_id`` is empty (the app has written the buyer on every row
      since 23 Sep 2026, so this is a plan it did not create) is still shown, marked: hiding it would show its owner
      a plan grid and let them buy twice. The portal stays strict and refuses it (``OWNER_UNCONFIRMED``). A row
      whose owner is someone else is never shown.

    A minor is refused first, then a scope other than "own"; then a rider whose age is not on record. Reads only.
    """
    from core import barn_scope, billing_access
    billing_access.require_not_minor(user)
    scope = _billing_scope(scope)
    if scope != OWN_SCOPE and barn_scope.is_barn_management(user):
        barn = await _resolve_barn(db, user)
        subscription = None
        if barn.get("subscription_id"):
            subscription = await db.subscriptions.find_one({"id": barn["subscription_id"]}, {"_id": 0})
        return barn, subscription, False
    if _rider_age_unknown(user):
        raise HTTPException(403, billing_access.REFUSAL)
    workspace_id = billing_workspace.personal_workspace_id(user)
    row = await db.barns.find_one({"id": workspace_id})
    if not row:   # in memory only: a read never creates the row
        row = {"id": workspace_id, "stripe_customer_id": None, "subscription_id": None, **_personal_row_fields(user)}
    subscription = None
    if row.get("subscription_id"):
        found = await db.subscriptions.find_one({"id": row["subscription_id"]}, {"_id": 0})
        if found and found.get("barn_id") == workspace_id:
            if found.get("owner_user_id") == user.get("id"):
                subscription = found
            elif not found.get("owner_user_id"):
                subscription = {**found, _OWNER_UNCONFIRMED_MARK: True}
    return row, subscription, True


def _held_for_review(user: dict) -> bool:
    """An account awaiting review, or rejected (``core.auth.pending_account_blocked``): it reaches this router and
    nothing of the product. Nothing is sold to a person who cannot use it (lead, 13 Nov 2026): a Checkout would start
    a trial and charge the card at day 14 while every product route still answered "awaiting review", and a rejected
    account could subscribe. Managing or cancelling a plan they already have stays open: that is the portal.

    Judged from the role the person signed up in (``home_role``), as ``_rider_age_unknown`` is: core.active_barn puts
    a request in another barn with the role held there, and a marketplace sign-up in a reviewed role with no review
    status on its record (held: a damaged record is never an approval) read as whatever it was in that barn, was not
    held, and was sold a plan (review of #1463, 14 Nov 2026)."""
    from core.auth import pending_account_blocked
    return pending_account_blocked({**user, "role": user.get("home_role") or user.get("role")}, None)


async def _own_free_period_over(db, user: dict, row: dict) -> bool:
    """Whether the gate refuses this person over their own workspace, ``row``, read-only because its free period
    ended unpaid (core/paywall_gate.own_free_period_read_only, one reading). A read that fails answers False, so the
    Billing page is never refused over it. Behind FINANCE_FEATURES=free_period: off, False, with nothing read."""
    from core import paywall_gate
    if row.get("id") != billing_workspace.personal_workspace_id(user):
        return False
    try:
        return await paywall_gate.own_free_period_read_only(db, user)
    except Exception:
        logger.warning("subscriptions: whether a free period ended could not be read", exc_info=True)
        return False


async def _own_account_view(db, user: dict, row: dict, subscription: Optional[dict], *,
                            free_period_over: Optional[bool] = None) -> dict:
    """What the My Membership page needs to word a person's own account truthfully when there is no plan to show."""
    # barn_id is never empty on a signed-in user (a legacy account with none reads "primary"), so being in a barn
    # means that barn exists, not merely that the id differs from their own account's. find_barn_doc is the one
    # existence check: it also finds a barn whose profile still lives in the older collection.
    from core.tenancy import find_barn_doc
    barn_id = user.get("barn_id")
    in_barn = bool(barn_id) and barn_id != row["id"] and bool(await find_barn_doc(db, barn_id, {"_id": 0, "id": 1}))
    awaiting = None
    chosen = normalize_plan_code(user.get("subscription_plan_code") or "")
    # PR F (the lead on #2136, 20 Dec 2026): once the gate says this person's own workspace is read-only because its
    # free period ended unpaid, the plan they chose is offered again, though the free period's row is still shown.
    over = free_period_over if free_period_over is not None else await _own_free_period_over(db, user, row)
    prior = 0
    if ((not subscription or over) and (user.get("subscription_status") or "").strip().lower() == "pending_payment"
            and chosen in SUBSCRIBABLE_TIERS
            and (over or await plans_ever_had(db, row["id"]) == 0)):
        # Chosen at sign-up and never paid for: no subscription has ever existed on this account, and none it paid
        # for has moved to a barn its owner created (the user row still reads "pending_payment" after that). Or its
        # free period is over and nothing was ever paid: the free period still counts for the trial, as checkout
        # counts it (plans_ever_had), so the pay button says what checkout will charge.
        awaiting = chosen
        prior = await plans_ever_had(db, row["id"]) if over else 0
    view = {"scope": OWN_SCOPE, "in_barn": in_barn, "plan_awaiting_payment": awaiting}
    if awaiting and _held_for_review(user):
        # Checkout refuses this account (below), so the page offers no pay button and says why.
        view["awaiting_review"] = True
    if awaiting:
        # The trial the Checkout for it will carry, by checkout's own rule, so the pay button can say whether today
        # is charged. No earlier row exists (counted above), so only an invited provider gets none. When the invite
        # cannot be read it is None, and the page then promises nothing about a trial.
        try:
            invited = await provider_was_invited(db, user) if awaiting == "service_provider_premium" else False
            view["awaiting_trial_days"] = trial_days_for(user, awaiting, prior, invited=invited) or 0
        except TrialEligibilityUnavailable:
            view["awaiting_trial_days"] = None
        # The two things checkout changes on a live session, by its own predicates: a founder proof carries no
        # trial, and automatic tax adds to the price the page shows.
        if _live_key_in_use() and _founder_proof_applies(user):
            view["awaiting_trial_days"] = 0
        view["awaiting_tax_at_checkout"] = _tax_added_at_checkout(_live_key_in_use())
    if subscription and subscription.get(_OWNER_UNCONFIRMED_MARK):
        view["owner_unconfirmed"] = True      # shown, but not manageable online: the portal refuses it
    return view


async def _resolve_or_create_barn(db, user, *, tier: Optional[str] = None, session=None) -> dict:
    """READ-OR-CREATE barn lookup. Used by mutating endpoints (checkout) that
    legitimately need a persisted barn row to attach Stripe customer + sub
    references. With ``session`` the read and the insert join the caller's
    transaction (a comp's grant, core/comped_plans.py), so a grant that fails
    leaves no workspace behind.
    """
    barn_id = _billing_workspace_id(user, tier)
    if not barn_id:
        raise HTTPException(400, "User is not associated with a barn.")
    joined = {"session": session} if session is not None else {}
    barn = await db.barns.find_one({"id": barn_id}, **joined)
    if barn:
        return barn
    barn = {"id": barn_id, "created_at": _now_iso()}
    if barn_id == billing_workspace.personal_workspace_id(user):
        barn.update({**_personal_row_fields(user),
                     "name": f"{user.get('full_name') or user.get('email') or 'Horse Owner'} Membership"})
    try:
        await db.barns.insert_one(barn, **joined)
    except DuplicateKeyError:
        # barns.id is unique (core/tenancy.BARN_ID_INDEX): another request created this workspace between the read
        # and the insert. A checkout carries on with that row. Inside a caller's transaction the error has aborted it,
        # so it is raised to that caller (a comp grant answers it 409, core/comped_plans).
        if session is not None:
            raise
        won = await db.barns.find_one({"id": barn_id})
        if won is None:
            raise
        return won
    return barn


def _allowed_origins() -> list[str]:
    """Whitelist of origins permitted as the Stripe success/cancel redirect
    base. Combines APP_BASE_URL (canonical) + REACT_APP_BACKEND_URL (preview)
    + ALLOWED_BILLING_ORIGINS (comma-separated extras). All values are
    stripped to scheme+host so a trailing path is ignored.
    """
    raw = [
        os.environ.get("APP_BASE_URL"),
        os.environ.get("REACT_APP_BACKEND_URL"),
        os.environ.get("FRONTEND_URL"),
    ]
    extras = (os.environ.get("ALLOWED_BILLING_ORIGINS") or "")
    raw += [v.strip() for v in extras.split(",")]
    out = []
    from urllib.parse import urlparse
    for v in raw:
        if not v:
            continue
        p = urlparse(v.strip().rstrip("/"))
        if not p.scheme or not p.netloc:
            continue
        out.append(f"{p.scheme}://{p.netloc}")
    return list(dict.fromkeys(out))  # de-dupe, preserve order


def _validate_origin_or_400(origin_url: str) -> str:
    """Return a normalized scheme+host origin if allow-listed; raise 400 if not.

    Codex finding #4: client-supplied origin_url must NOT be trusted blindly.
    """
    if not origin_url or not origin_url.startswith(("http://", "https://")):
        raise HTTPException(400, "origin_url must be an absolute http(s) URL.")
    from urllib.parse import urlparse
    parsed = urlparse(origin_url.rstrip("/"))
    candidate = f"{parsed.scheme}://{parsed.netloc}"
    allowed = _allowed_origins()
    if not allowed:
        # No allow-list configured at all — refuse rather than open up.
        raise HTTPException(
            500,
            "Server origin allow-list is empty. Configure APP_BASE_URL.",
        )
    if candidate not in allowed:
        raise HTTPException(
            400,
            "origin_url is not in the allow-listed frontend origins.",
        )
    return candidate


async def _ensure_stripe_customer(db, user, barn, *, client) -> str:
    """Lazy Stripe Customer creation. Stamps barn.stripe_customer_id once.

    ``barn`` may be stale, so two tabs can both get here. Only a barn with no customer takes the stamp; the other
    request deletes the customer it made and uses the one stored, or the barn's owner could pay on a customer the
    portal never opens (#960).

    Takes an already-constructed client (rather than reaching for the global
    ``stripe`` module) so a single checkout request shares one client
    instance across the customer-create and session-create calls, per
    core/stripe_client.py's own "don't mutate the global Stripe API key" design.
    """
    existing = barn.get("stripe_customer_id")
    if existing:
        return existing
    customer = await asyncio.to_thread(client.v1.customers.create, params={
        "email": user.get("email"),
        "name": user.get("full_name") or user.get("email"),
        "metadata": {
            "barn_id": barn["id"],
            "billing_scope": barn.get("billing_scope") or "facility",
            "account_type": barn.get("account_type") or "facility",
            "owner_user_id": user["id"],
            "equinesync_managed": "true",
        },
    })
    await db.barns.update_one(
        {"id": barn["id"], "stripe_customer_id": {"$in": [None, ""]}},
        {"$set": {
            "stripe_customer_id": customer["id"],
            "stripe_customer_updated_at": _now_iso(),
        }},
    )
    stored = await db.barns.find_one({"id": barn["id"]}, {"_id": 0, "stripe_customer_id": 1})
    winner = (stored or {}).get("stripe_customer_id")
    if not winner or winner == customer["id"]:
        return customer["id"]
    try:
        await asyncio.to_thread(client.v1.customers.delete, customer["id"])
    except Exception as error:  # an empty customer left behind harms nobody; the checkout carries on
        logger.warning("a duplicate Stripe customer %s could not be deleted (%s)", customer["id"], type(error).__name__)
    return winner


def _integration_identifier() -> str:
    """A short, opaque, non-PII tag stamped on live Checkout Sessions so a
    live transaction can be traced back to EquineSync's integration without
    embedding any account/barn identifier in the Stripe object itself."""
    import random
    import string
    suffix = "".join(random.choices(string.ascii_lowercase, k=8))
    return f"equinesync_checkout_{suffix}"


def _live_key_in_use() -> bool:
    return stripe_key_mode(os.environ.get("STRIPE_API_KEY")) in {"restricted_live", "secret_live"}


def _founder_proof_applies(user: dict) -> bool:
    """A founder proof (Directive 23, FD-2026-09-23-31) must produce one real charge: while the proof flag is on, a
    live session opened by a platform billing role carries no trial. One predicate, for the checkout that drops the
    trial and for the page that says whether today is charged."""
    return (stripe_env_flag_enabled("STRIPE_LIVE_FOUNDER_CHECKOUT_PROOF_ENABLED")
            and has_platform_role(user, *_BILLING_PLATFORM_ROLES)
            and privileged_session.ok(user))  # P01-D (D-03)


def _tax_added_at_checkout(is_live_session: bool) -> bool:
    """Automatic tax is a separate, explicitly flagged step, and only ever on a live session."""
    return bool(is_live_session and stripe_env_flag_enabled("STRIPE_LIVE_AUTOMATIC_TAX_ENABLED"))


def _require_stripe_session_guard(session_kind: str) -> bool:
    """Gate a live-money Stripe session behind founder readiness approval.

    Returns True when the caller is operating against a live Stripe key (so
    the checkout-params builder can apply the extra live-only fields, and the
    caller can additionally check platform billing authority); returns False
    for an ordinary test/dev key, where no gating applies at all. Raises 503
    when a live session isn't readiness-approved — never silently downgrades
    a live request to a no-op.
    """
    if not _live_key_in_use():
        return False
    # FD-2026-10-07-51: STRIPE_LIVE_CHECKOUT_ENABLED (or _PORTAL_) is the one
    # kill switch for a live session. Who may buy which plan is the role
    # table (_require_checkout_permission), the same as in test mode. The
    # founder-proof flag no longer gates checkout; it only selects the
    # no-trial proof behaviour for platform billing roles (see checkout).
    live_ok = stripe_live_session_enabled(session_kind)
    if not live_ok:
        raise HTTPException(
            503,
            f"Live {session_kind} requires founder readiness approval before it can be enabled.",
        )
    return True


def _checkout_open() -> bool:
    """Whether POST /subscriptions/checkout would open a Stripe session now, by the predicate its live-key guard asks
    (``_require_stripe_session_guard("checkout")``): always with a test or missing key, and with a live key only while
    STRIPE_LIVE_CHECKOUT_ENABLED is on. GET /subscriptions/me says it (#1618, lead's ruling of 9 Dec 2026), so no
    screen offers a web purchase that the guard refuses. The store's sheet in the app is not governed by it."""
    return stripe_live_session_enabled("checkout")


CHECKOUT_RETRY = "We couldn't prepare your checkout. Nothing was charged; please try again in a moment."
# A Checkout carrying the reinstatement fee got no answer from Stripe and could not be checked, or the fee could not be
# put back after a create that made nothing: the fee is held until the recovery of an abandoned claim
# (core.dunning.settle_uncertain_fee_checkout, release_checkout_fee), and "in a moment" would be untrue.
FEE_CHECKOUT_HELD = ("We couldn't confirm your checkout with our payment processor, so another can't be started "
                     "yet. Nothing was charged. Please try again in about {wait}.")
# A Checkout carrying the fee got no answer from Stripe, and a session carrying its claim was then found paid: what
# was charged is not known here, so this says nothing about it. (A session found paid whose claim had changed is
# recorded by its own webhook as a payment; it does not credit the debt.)
FEE_CHECKOUT_UNCONFIRMED = ("We couldn't confirm your checkout with our payment processor. Refresh this page in a "
                            "few minutes to see whether your payment went through before you try again.")


def _fee_unavailable(held_for_seconds: Optional[int] = None) -> HTTPException:
    """The 503 for a fee that cannot go on a Checkout now. Held as unconfirmed: it says nothing was charged and when
    to try again, with the same wait in ``Retry-After``. Otherwise the ordinary "try again in a moment"."""
    if not held_for_seconds:
        return HTTPException(503, CHECKOUT_RETRY)
    minutes = max(1, -(-int(held_for_seconds) // 60))
    return HTTPException(503, FEE_CHECKOUT_HELD.format(wait="1 minute" if minutes == 1 else f"{minutes} minutes"),
                         headers={"Retry-After": str(int(held_for_seconds))})
PLAN_STILL_SETTING_UP = "Your new subscription is still being set up. Nothing was charged; please try again in a few minutes."


def _automatic_tax_params(is_live_session: bool) -> dict:
    """What a session carries when tax is added at checkout. Whether it is, is ``_tax_added_at_checkout``: the one
    predicate the plan Checkout, the fee Checkout and the page's words all read (#1463 lifted it out of the route;
    #960 had its own copy of the same rule here, and of ``_live_key_in_use``)."""
    if _tax_added_at_checkout(is_live_session):
        return {"automatic_tax": {"enabled": True}, "customer_update": {"address": "auto"},
                "billing_address_collection": "required"}
    return {}


async def _tax_fee_line_like(db, client, fee_claim: dict, price_id: Optional[str]) -> None:
    """Taxes the fee line like a plan price, so a session with automatic tax accepts it. A failed read puts the
    fee back and opens no session."""
    from core.dunning import release_checkout_fee
    if not price_id:
        return
    try:
        tax_behavior = stripe_value(await asyncio.to_thread(client.v1.prices.retrieve, price_id), "tax_behavior")
    except Exception:
        logger.exception("subscriptions.checkout plan price read failed")
        if not await release_checkout_fee(db, fee_claim, client=client):
            raise _held_fee()
        raise HTTPException(503, CHECKOUT_RETRY)
    if tax_behavior in ("exclusive", "inclusive"):
        fee_claim["line_item"]["price_data"]["tax_behavior"] = tax_behavior


def _held_fee() -> HTTPException:
    """The answer for a fee claim just marked held: nothing was charged, and when to try again."""
    from core.dunning import FEE_CLAIM_ABANDONED_AFTER
    return _fee_unavailable(int(FEE_CLAIM_ABANDONED_AFTER.total_seconds()))


async def _create_checkout_session(db, client, params: dict, fee_claim: Optional[dict]):
    """Creates the session. With a fee on it: the customer it is created on goes on the claim first (so a session
    whose answer is lost can be found); a definite refusal puts the fee back at once; any other failure is settled
    first (``settle_uncertain_fee_checkout``: found and expired, attached if paid, or held); a fee that cannot be put
    back is held. A claim lost meanwhile expires the session so it can't be paid."""
    from core.dunning import (attach_checkout_fee, create_known_not_to_have_happened, record_claim_session_customer,
                              release_checkout_fee, settle_uncertain_fee_checkout)
    if fee_claim:
        try:
            recorded = await record_claim_session_customer(db, fee_claim, params.get("customer"))
        except Exception:
            logger.exception("subscriptions.checkout could not record the fee claim's session customer")
            recorded = False
        if not recorded:
            # Nothing is created: a session on a customer the claim does not name could not be found again.
            if not await release_checkout_fee(db, fee_claim, client=client):
                raise _held_fee()
            raise HTTPException(503, CHECKOUT_RETRY)
    try:
        session = await asyncio.to_thread(client.v1.checkout.sessions.create, params=params)
    except Exception as ex:
        logger.exception("subscriptions.checkout create failed")
        if fee_claim:
            if create_known_not_to_have_happened(ex):
                # Stripe refused: nothing was created, and the fee goes back at once, or is held if it can't.
                if not await release_checkout_fee(db, fee_claim, client=client):
                    raise _held_fee() from ex
            else:
                settled = await settle_uncertain_fee_checkout(db, fee_claim, client=client)
                if settled == "held":
                    # No answer, and the session it may have made could not be checked, or the fee could not be put
                    # back: the fee is not given back blind. The person is told nothing was charged and when to try
                    # again. True here: "held" means no session was found paid, and the one the create made was
                    # never handed out (it raised).
                    raise _held_fee() from ex
                if settled in ("attached", "paid_not_attached"):
                    # A session carrying this claim was found paid: never "nothing was charged".
                    raise HTTPException(503, FEE_CHECKOUT_UNCONFIRMED) from ex
        if isinstance(ex, stripe.error.StripeError):
            raise HTTPException(502, f"Could not start checkout: {ex}")
        raise HTTPException(502, "Could not start checkout.")
    if fee_claim and not await attach_checkout_fee(db, fee_claim, session["id"]):
        # Another request recovered the claim meanwhile: this session must not be paid.
        try:
            await asyncio.to_thread(client.v1.checkout.sessions.expire, session["id"])
        except Exception:
            logger.exception("subscriptions.checkout could not expire a session whose fee claim was lost")
        raise HTTPException(503, CHECKOUT_RETRY)
    return session


async def _open_fee_only_checkout(db, client, fee_claim: dict, *, metadata: dict, origin: str, tax_price_id: Optional[str],
                                  is_live_session: bool, own_scope: bool = False, before_create=None):
    """The reinstatement fee alone, on a Checkout of its own, for a barn that already has a plan: never a plan.
    The payment intent carries the debt too, because a refund or chargeback sees only that, not the session.
    ``own_scope``: a manager paid the fee on their own plan, so the page they return to says "paid" on that balance
    and not on the barn's, which is on the same page. ``before_create`` is awaited last, just before the session is
    created: the routes pass the shared-customer check there, so it is asked again after the reads in between."""
    from core.dunning import FEE_CHECKOUT_EXPIRES_AFTER, FEE_DESCRIPTION
    await _tax_fee_line_like(db, client, fee_claim, tax_price_id)
    if before_create is not None:
        await before_create()
    session_metadata = {**metadata, **fee_claim["metadata"], "dunning_fee_claim": fee_claim["token"]}
    return await _create_checkout_session(db, client, {
        "mode": "payment",
        "payment_method_types": ["card"],
        "customer": fee_claim["customer"],
        "line_items": [fee_claim["line_item"]],
        "success_url": f"{origin}/billing/subscription?reinstatement=paid" + ("&scope=own" if own_scope else ""),
        "cancel_url": f"{origin}/billing/subscription?cancelled=1",
        "payment_intent_data": {"description": FEE_DESCRIPTION,
                                "metadata": {"barn_id": metadata["barn_id"], **fee_claim["metadata"]}},
        # A promotion code could discount the fee; any discount on it is support's call (#960 review).
        "allow_promotion_codes": False,
        "integration_identifier": _integration_identifier(),
        "metadata": session_metadata,
        "expires_at": int((datetime.now(timezone.utc) + FEE_CHECKOUT_EXPIRES_AFTER).timestamp()),
        **_automatic_tax_params(is_live_session),
    }, fee_claim)


async def _refuse_fee_on_a_shared_customer(db, user: dict, barn: dict, fee_claim: dict, *, client) -> None:
    """A fee-only Checkout opens on the customer the ended plan's row carries, not the account row's. On a person's
    own account that customer is checked as the portal checks it: an old personal plan row can carry a barn's
    customer, and a Checkout on it would show that account's billing details (CodeRabbit, #960). Refused with the
    portal's words; nothing is sold and the fee goes back. A barn's own management is not checked, for the reason
    the portal's guard is not: a member's old row carrying the barn's customer must not lock its managers out.

    One case is let through (``_fee_customer_is_their_own_barns``; the group lead's ruling, 18 Nov 2026). It is asked
    when the fee is claimed and again just before the session is created, from what is stored at each moment."""
    from core.dunning import release_checkout_fee
    if barn.get("id") != billing_workspace.personal_workspace_id(user):
        return
    if not await billing_workspace.customer_on_another_account(db, fee_claim.get("customer"), barn["id"]):
        return
    if await _fee_customer_is_their_own_barns(db, user, barn, fee_claim):
        return
    await release_checkout_fee(db, fee_claim, client=client)
    raise HTTPException(409, dict(CUSTOMER_SHARED))


async def _fee_customer_is_their_own_barns(db, user: dict, barn: dict, fee_claim: dict) -> bool:
    """The one shared customer a person's own fee Checkout may open on (#960 round six, F1). A debt left on their own
    account holds the barn they created, and the plan's Stripe customer went to that barn with the plan
    (``core.barn_plan``), so the debt's row carries the barn's customer. All three must hold, each read now and
    never taken from the request or the claim:

    (i) the debt's row records the barn it holds (``dunning_holds_barn_id``, written only by the move);
    (ii) this person may bill that barn today (``may_bill_barn``, the rule checkout applies);
    (iii) no account other than their own and that barn holds the customer.

    Then the Checkout shows them nothing they cannot already open as that barn's manager. Anyone else is refused as
    before: a person who no longer manages the barn, a customer a third account also holds, a row with no record."""
    from core.dunning import HOLDS_BARN_FIELD
    row = await db.subscriptions.find_one({"stripe_subscription_id": fee_claim.get("subscription_id")},
                                          {"_id": 0, HOLDS_BARN_FIELD: 1}) or {}
    held = row.get(HOLDS_BARN_FIELD)
    if not held:
        return False
    person = await db.users.find_one({"id": user.get("id")}, {"_id": 0})
    if not person or not await billing_workspace.may_bill_barn(db, person, held):
        return False
    return not await billing_workspace.customer_on_another_account(db, fee_claim.get("customer"), barn["id"],
                                                                   also=(held,))


def build_router(*, db, get_current_user) -> APIRouter:
    router = APIRouter(tags=["subscriptions-15a"])

    # ------------------------------------------------------------------
    # Plan catalog (public — but require auth for parity with other API)
    # ------------------------------------------------------------------
    @router.get("/billing/plans")
    async def list_plans(user=Depends(get_current_user)):
        cursor = db.plans.find({"active": True}, {"_id": 0})
        plans = await cursor.to_list(length=50)
        plans.sort(key=lambda p: p.get("display_order", PLAN_ORDER.get(p["tier_code"], 999)))
        return [_plan_to_public(p) for p in plans]

    # ------------------------------------------------------------------
    # Phase 15.G — Public plans (no auth)
    # ------------------------------------------------------------------
    # Used by the unauthenticated Landing pricing band so the static
    # LANDING_PLANS mirror can be retired. STRIPS operational secrets
    # (stripe_price_id_*, stripe_product_id, has_monthly / has_annual)
    # so a public scrape can't infer whether Stripe setup is complete.
    # Cached at the edge for 5 minutes (decision #4a).
    @router.get("/billing/plans-public")
    async def list_plans_public(response: Response):
        cursor = db.plans.find({"active": True}, {"_id": 0})
        plans = await cursor.to_list(length=50)
        plans.sort(key=lambda p: p.get("display_order", PLAN_ORDER.get(p["tier_code"], 999)))
        scrubbed = []
        for p in plans:
            pub = _plan_to_public(p)
            for k in ("stripe_price_id_monthly", "stripe_price_id_six_month", "stripe_price_id_annual",
                      "stripe_product_id", "has_monthly", "has_six_month", "has_annual"):
                pub.pop(k, None)
            scrubbed.append(pub)
        response.headers["Cache-Control"] = "public, max-age=300"
        return scrubbed

    # ------------------------------------------------------------------
    # Usage read (soft-warn only; never blocks)
    # ------------------------------------------------------------------
    @router.get("/billing/addons")
    async def list_billing_addons(user=Depends(get_current_user)):
        # Read-only resolver keeps this barn-scoped without creating barns from
        # a catalog read. Add-on subscription item mutations remain deferred.
        await _resolve_barn(db, user)
        rows = await db.subscription_addons.find(
            {"is_active": True},
            {"_id": 0, "stripe_product_id": 0, "stripe_price_id": 0},
        ).to_list(length=100)
        if not rows:
            rows = [
                {
                    "addon_code": addon_code,
                    "billing_provider": "stripe",
                    "billing_channel": "web",
                    "recurring": True,
                    "limit_field": cfg.get("limit_field"),
                    "quantity_field": cfg.get("quantity_field"),
                    "is_active": True,
                }
                for addon_code, cfg in ADDON_PRICE_CATALOG.items()
            ]
        return {"addons": scrub_addon_catalog(rows)}

    @router.get("/billing/usage")
    async def get_usage(scope: Optional[str] = None, user=Depends(get_current_user)):
        # Codex finding #2: read-only resolver. NEVER mutates the DB.
        barn, sub, _own = await _billing_account(db, user, scope)
        # Resolve current limits: prefer the provider-neutral 15R mirror, else
        # fall back to the legacy subscription snapshot, else Free plan limits.
        ent = None
        plan_tier = "free"
        limits_source = "free_plan_fallback"
        # Asked at read time: a free period's stored limits lapse with its end (PR C, entitlements.limits_in_force).
        from core.entitlements import limits_in_force
        account_limits = limits_in_force(
            await db.account_usage_limits.find_one({"account_id": barn["id"]}, {"_id": 0}))
        if account_limits:
            plan_tier = account_limits.get("plan_code", "free")
            plan_doc = await db.plans.find_one({"tier_code": plan_tier}, {"_id": 0})
            plan_limits = (plan_doc or {}).get("feature_limits") or {}
            staff_limit = account_limits.get("staff_limit")
            owner_manager_limit = account_limits.get("owner_manager_limit")
            users_limit = (
                None
                if staff_limit is None or owner_manager_limit is None
                else int(staff_limit or 0) + int(owner_manager_limit or 0)
            )
            ent = {
                **plan_limits,
                "horses": account_limits.get("horse_limit"),
                "staff_seats": account_limits.get("staff_limit"),
                "owner_manager_seats": account_limits.get("owner_manager_limit"),
                "lesson_participants": account_limits.get("lesson_participant_limit"),
                "users": users_limit,
            }
            limits_source = "account_usage_limits"
        if not ent and sub:
            ent = sub.get("entitlements_snapshot")
            plan_tier = sub.get("plan_tier_code", "free")
            limits_source = "legacy_subscription_snapshot"
        if not ent:
            free_plan = await db.plans.find_one({"tier_code": "free"}, {"_id": 0})
            ent = (free_plan or {}).get("feature_limits") or {}

        horses_used = await db.horses.count_documents({"barn_id": barn["id"]})
        # Prefer the future billing_seat_type field when present. Fallback to
        # role only for older rows that have not been migrated yet. Invited
        # owner portal accounts must never count as paid staff seats.
        staff_used = await db.users.count_documents({
            "barn_id": barn["id"],
            "role_status": {"$ne": "rejected"},
            "$or": [
                {"billing_seat_type": "staff"},
                {
                    "$and": [
                        {"billing_seat_type": {"$in": [None, ""]}},
                        {"role": {"$in": BILLABLE_STAFF_ROLES}},
                    ],
                },
            ],
        })
        owner_manager_used = await db.users.count_documents({
            "barn_id": barn["id"],
            "role_status": {"$ne": "rejected"},
            "$or": [
                {"billing_seat_type": "owner_manager"},
                {
                    "$and": [
                        {"billing_seat_type": {"$in": [None, ""]}},
                        {"role": {"$in": BILLABLE_OWNER_MANAGER_ROLES}},
                    ],
                },
            ],
        })
        users_used = staff_used + owner_manager_used
        from core import student_reach
        # The count follows GET /riders: a person withheld from a student counts without that student's rows.
        lesson_participants_used = await db.riders.count_documents(await student_reach.riders_read(
            db, user, {"barn_id": barn["id"]}, unread=student_reach.RIDER_UNREAD))
        usage = {
            "horses": build_usage_entry(
                key="horses",
                used=horses_used,
                limit=ent.get("horses"),
                plan_code=plan_tier,
            ),
            # Backward-compatible aggregate used by existing dashboard cards.
            "users": build_usage_entry(
                key="users",
                used=users_used,
                limit=ent.get("users"),
                plan_code=plan_tier,
            ),
            "staff": build_usage_entry(
                key="staff",
                used=staff_used,
                limit=ent.get("staff_seats"),
                plan_code=plan_tier,
            ),
            "owner_managers": build_usage_entry(
                key="owner_managers",
                used=owner_manager_used,
                limit=ent.get("owner_manager_seats"),
                plan_code=plan_tier,
            ),
            "lesson_participants": build_usage_entry(
                key="lesson_participants",
                used=lesson_participants_used,
                limit=ent.get("lesson_participants"),
                plan_code=plan_tier,
            ),
            "storage_gb": build_usage_entry(
                key="storage_gb",
                used=0,
                limit=ent.get("storage_gb"),
                plan_code=plan_tier,
            ),
        }
        return {
            "barn_id": barn["id"],
            "plan_tier_code": plan_tier,
            "limits_source": limits_source,
            "usage": usage,
            "add_on_suggestions": build_addon_suggestions(usage),
            "feature_flags": {
                "advanced_reporting": bool(ent.get("advanced_reporting")),
                "medical_records": bool(ent.get("medical_records")),
                "messaging": bool(ent.get("messaging")),
                "calendar_integrations": bool(ent.get("calendar_integrations")),
                "api_access": bool(ent.get("api_access")),
                "dedicated_support": bool(ent.get("dedicated_support")),
            },
        }

    # ------------------------------------------------------------------
    # Subscription Checkout (public paid tiers + local free finalize)
    # ------------------------------------------------------------------
    @router.post("/subscriptions/checkout")
    async def create_subscription_checkout(body: CheckoutBody, user=Depends(get_current_user)):
        from core.billing_access import require_not_minor
        require_not_minor(user)
        if _held_for_review(user):
            # Before anything is read or created: no account row, no Stripe customer, no session.
            from core.auth import PENDING_REFUSAL
            raise HTTPException(403, PENDING_REFUSAL)
        tier = normalize_plan_code(body.plan_tier_code)
        cycle = (body.billing_cycle or "").strip().lower()
        if tier in CONTACT_SALES_TIERS:
            raise HTTPException(400, f"{tier} is contact-sales only. Please reach out to our team.")

        # Phase 15.G — local free-tier finalize. Mirrors the legacy
        # /api/membership/checkout {tier:"free"} behaviour without a
        # Stripe round-trip. Returns {url: null} so the FE navigates to
        # /dashboard. Free tiers are SOLO-user tiers per the Phase 15 charter
        # — no `barn:manage` requirement so marketplace signups can finalize
        # without an admin role. Someone who does not manage their barn
        # finalizes on their own workspace, never the facility's
        # (core.billing_workspace).
        if tier in LOCAL_FREE_TIERS:
            # Lead's ruling, 10 Nov 2026: "free" is never a self-serve horse owner's choice (core/paywall_gate.py).
            # Finalizing it would also spend the 14-day trial (prior_total below counts every row).
            from core import paywall_gate
            if paywall_gate.applies_to(user):
                raise HTTPException(422, paywall_gate.signup_detail(user.get("role")))
            barn = await _resolve_or_create_barn(db, user, tier=tier)
            await _require_may_bill(db, user, barn)
            current = await db.subscriptions.find_one({"id": barn.get("subscription_id")}, {"_id": 0}) if barn.get("subscription_id") else None
            if (current and subscription_provider(current) not in ("manual", "free")
                    and current.get("status") in ("active", "trialing", "past_due")):
                raise HTTPException(409, "This account has an active paid plan; change or cancel it in billing first.")
            plan = await db.plans.find_one({"tier_code": tier}, {"_id": 0})
            snapshot = (plan or {}).get("feature_limits") or {}
            now = _now_iso()
            # Phase 15.G round-2 (Codex blocker #2): give the free portal row a
            # stable id and stamp barn.subscription_id so /subscriptions/me
            # (which reads barn.subscription_id) actually surfaces it. The
            # id is barn-scoped + deterministic so re-runs are idempotent.
            free_sub_id = f"{tier}_{barn['id']}"
            await db.subscriptions.update_one(
                {"barn_id": barn["id"], "stripe_subscription_id": None,
                 "plan_tier_code": tier},
                {"$set": {"id": free_sub_id, "status": "active",
                          "billing_cycle": None,
                          "entitlements_snapshot": snapshot,
                          "updated_at": now, "last_event_at": now},
                 # No stripe_subscription_id on a manual/free row: the field is
                 # Stripe-only and the unique index covers strings only.
                 "$setOnInsert": {"barn_id": barn["id"],
                                  "plan_tier_code": tier,
                                  "owner_user_id": user.get("id"),
                                  "amount_cents": 0,
                                  "created_at": now,
                                  "pending_emails": []}},
                upsert=True,
            )
            await db.barns.update_one(
                {"id": barn["id"]},
                {"$set": {"subscription_entitlements": snapshot,
                          "subscription_tier_code": tier,
                          "subscription_id": free_sub_id,
                          "subscription_updated_at": now}},
            )
            await sync_account_subscription_records(db, {
                "id": free_sub_id,
                "barn_id": barn["id"],
                "owner_user_id": user.get("id"),
                "plan_tier_code": tier,
                "status": "active",
                "billing_provider": "manual",
                "purchase_platform": "admin",
                "amount_cents": 0,
            })
            return {"url": None, "session_id": None, "tier": tier}

        # Paid tiers: self-service roles for owner/trainer/barn plans; fail
        # closed to barn:manage for future tiers.
        _require_checkout_permission(user, tier)
        if tier not in SUBSCRIBABLE_TIERS:
            raise HTTPException(400, f"Tier '{tier}' is not subscribable. Choose one of {sorted(SUBSCRIBABLE_TIERS)}.")
        # While the paywall gate covers the account it buys a plan of its own family: any other paid plan would
        # count as paid, and a barn owner's management permission lets them start one (core/paywall_gate.py).
        from core import paywall_gate
        if paywall_gate.checkout_refuses_tier(user, tier):
            raise HTTPException(422, paywall_gate.checkout_detail(user.get("role")))
        # A manager whose barn the barn rule refuses is sold the barn's plan and no other: a plan of their own would
        # be charged to their own account and open nothing.
        if await paywall_gate.barn_checkout_refuses_tier(db, user, tier):
            raise HTTPException(422, dict(paywall_gate.BARN_CHECKOUT_DETAIL))
        if cycle not in BILLING_CYCLES:
            raise HTTPException(400, f"billing_cycle must be one of {', '.join(BILLING_CYCLES)}.")
        # FD-2026-09-11-03: one active subscription per account from one source.
        # An account whose active subscription was sold by the App Store or
        # Google Play changes or cancels it there, never through a second
        # Stripe checkout. Read-only lookup, before any Stripe call.
        # A debt's fee-only Checkout sells no plan, so it is no conflict (#960): the claim below decides.
        from core.dunning import barn_debt
        source_conflict = None
        current_barn = await _resolve_barn(db, user, tier=tier)
        try:
            await assert_no_active_source_conflict(db, current_barn, "stripe")
        except SubscriptionSourceConflict as conflict:
            if not ((await barn_debt(db, current_barn.get("id"))) or {}).get("fee_cents"):
                raise HTTPException(409, conflict.detail)
            source_conflict = conflict
        origin = (body.origin_url or "").rstrip("/")
        normalized_origin = _validate_origin_or_400(origin)

        plan = await db.plans.find_one({"tier_code": tier, "active": True}, {"_id": 0})
        if not plan:
            raise HTTPException(500, f"Plan '{tier}' not yet provisioned in this environment.")
        # A cycle the tier does not price (six-month on most tiers) is a client
        # error, not a provisioning gap; a priced cycle with no Price ID is.
        if plan.get(f"{cycle}_price_cents") is None:
            raise HTTPException(400, f"Plan '{tier}' is not sold on the {cycle} cycle.")
        price_id = plan.get(f"stripe_price_id_{cycle}")
        if not price_id:
            raise HTTPException(500, f"Plan '{tier}' is missing a Stripe Price for cycle={cycle}.")

        # Live-key gate — 503 while STRIPE_LIVE_CHECKOUT_ENABLED is off. No-op
        # for a test/dev key. Any account the role table lets buy a plan may
        # open a live session for its own barn or practice (FD-2026-10-07-51);
        # the founder-proof mode below is the one place platform billing
        # authority still matters.
        is_live_session = _require_stripe_session_guard("checkout")
        founder_proof_session = is_live_session and _founder_proof_applies(user)

        # Mutating endpoint — barn row may need to be created so we can
        # attach the Stripe customer + subscription references.
        barn = await _resolve_or_create_barn(db, user, tier=tier)
        await _require_may_bill(db, user, barn)

        # 14-day trial only if this barn has no prior subscription. Decided
        # before any Stripe call, so an unreadable invite leaves nothing behind.
        # Every plan the account has had, wherever it sits now: a plan bought here that moved to the barn its buyer
        # created still counts, so there is no second trial. One read (plans_ever_had), asked again by both re-checks.
        prior_total = await plans_ever_had(db, barn["id"])
        # One paid Stripe plan in force, no second Checkout (PLAN_IN_FORCE; the cross-source rule above is the same
        # rule for a store plan). Asked only of an account that has had a plan, and before any Stripe call:
        # nothing is created or expired for a refused request.
        # #960, the one kind of request that goes on: a barn with an ended plan that still owes. It is answered
        # below, by what it owes: its reinstatement fee alone on a Checkout that sells no plan (the claim,
        # ``fee_only``), or the sentence that says what is still owed (``debt_refusal``). ``plan_in_force`` lets
        # nothing else come of the request: no plan session is looked for, made or handed back.
        plan_in_force = bool(prior_total) and await _stripe_plan_in_force(db, barn["id"])
        if plan_in_force and not await barn_debt(db, barn["id"]):
            raise HTTPException(409, dict(PLAN_IN_FORCE))
        try:
            invited = await provider_was_invited(db, user) if tier == "service_provider_premium" else False
        except TrialEligibilityUnavailable:
            raise HTTPException(503, "We couldn't confirm whether this plan includes a free trial. "
                                     "Nothing was charged; please try again in a moment.")
        trial_days: Optional[int] = trial_days_for(user, tier, prior_total, invited=invited)
        client = stripe_client(os.environ.get("STRIPE_API_KEY"))
        # A founder proof (Directive 23, FD-2026-09-23-31) must produce one
        # real charge, so a live session opened by a platform billing role
        # while the proof flag is on carries no trial. A customer's session
        # keeps its trial whatever the flag reads.
        if founder_proof_session:
            trial_days = None
        # The pay card's words are true when the page loads, not when the button is pressed: with Billing open in
        # two tabs, a trial Checkout completed in one leaves the other saying "You are not charged today" over a
        # button whose Checkout now charges today. The button sends the trial it was told; a different answer is
        # refused before anything is made, and the page reads again (lead, 14 Nov 2026).
        if body.expected_trial_days is not None and int(body.expected_trial_days) != int(trial_days or 0):
            raise HTTPException(409, dict(TERMS_CHANGED))
        # Decided once, here: the terms the guard compares and the session's own parameters read this one value.
        tax_at_checkout = _tax_added_at_checkout(is_live_session)

        # One Checkout in flight for the account, and for the person (core.checkout_in_flight). Before anything is
        # created at Stripe: an open session carrying these same terms is handed back, a payment still being
        # confirmed is refused, and anything else in flight is expired first.
        from core import checkout_in_flight
        wanted = checkout_in_flight.terms(price_id=price_id, trial_days=trial_days, tax_at_checkout=tax_at_checkout,
                                          origin=normalized_origin)

        def answer(held: dict) -> dict:
            return {"url": held["url"], "session_id": held["id"], "tier": tier, "billing_cycle": cycle,
                    "trial_days": trial_days}
        held = None if plan_in_force else await checkout_in_flight.in_flight(db, client, user=user, account=barn, wanted=wanted)
        # The trial above was decided from a count made before Stripe was read. A plan stored for this account in
        # between (the webhook of a payment just made landing while this request read its session) changes that
        # answer, and the session about to be made, or an open one about to be handed back, would carry a second
        # trial. Refused once; the next press starts from the plan that is there (independent reviews, 14 Nov 2026).
        # In force is asked again whatever the count says: a plan stored earlier as incomplete is already counted,
        # and turns active without a new row (independent review, 15 Nov 2026).
        if not plan_in_force and await _stripe_plan_in_force(db, barn["id"]):
            raise HTTPException(409, dict(PLAN_IN_FORCE))
        if await plans_ever_had(db, barn["id"]) != prior_total:
            raise HTTPException(409, dict(checkout_in_flight.JUST_CONFIRMED))
        if held:
            return answer(held)
        customer_id = await _ensure_stripe_customer(db, user, barn, client=client)

        success_url = f"{normalized_origin}/billing/success?session_id={{CHECKOUT_SESSION_ID}}"
        cancel_url = f"{normalized_origin}/billing/subscription?cancelled=1"

        session_metadata = {
            "barn_id": barn["id"],
            "billing_scope": barn.get("billing_scope") or "facility",
            "account_type": barn.get("account_type") or "facility",
            "owner_user_id": user["id"],
            "plan_tier_code": tier,
            "billing_cycle": cycle,
            "equinesync_managed": "true",
        }
        # The same metadata rides on the Subscription itself (Directive 23
        # finding, 23 Sep 2026): Stripe delivers customer.subscription.created
        # and the first invoice events in no fixed order relative to
        # checkout.session.completed, and only the session carried the tenant.
        # With the metadata on the subscription every downstream event
        # resolves its barn on first delivery instead of waiting for a retry.
        sub_data = {"metadata": dict(session_metadata)}
        if trial_days:
            sub_data["trial_period_days"] = trial_days
        checkout_params = {
            "mode": "subscription",
            # Card only, explicitly. The Dashboard's default payment-method configuration
            # is not a decision surface: on 28 Sep 2026 Pay by Bank, Zip and Affirm were
            # switched on there while enabling ACH for trainer packages (Directive 26), and
            # without this line every such toggle would have reached this live surface.
            "payment_method_types": ["card"],
            "customer": customer_id,
            "line_items": [{"price": price_id, "quantity": 1}],
            "success_url": success_url,
            "cancel_url": cancel_url,
            "subscription_data": sub_data,
            "allow_promotion_codes": True,
            "integration_identifier": _integration_identifier(),
            "metadata": session_metadata,
        }
        # Automatic tax is a separate, explicitly-flagged activation step, never bundled in by default even once
        # live checkout itself is on (``_tax_added_at_checkout``, decided once above as ``tax_at_checkout``).
        checkout_params.update(_automatic_tax_params(is_live_session))
        # #960 (founder decision, 3 Nov): a barn re-subscribing while an old debt is ended owing pays the $50
        # reinstatement fee on this Checkout, as a one-time line (core.dunning.claim_checkout_fee).
        from core.dunning import (FEE_CHECKOUT_EXPIRES_AFTER, CheckoutFeeUnavailable, claim_checkout_fee, debt_refusal,
                                  release_checkout_fee, unseen_stripe_plan)
        try:
            fee_claim = await claim_checkout_fee(db, barn["id"], client=client)
        except CheckoutFeeUnavailable as unavailable:
            raise _fee_unavailable(unavailable.held_for_seconds)
        if fee_claim and fee_claim["fee_only"]:
            # The barn already has a live plan: the fee alone, on a Checkout of its own, never a second plan.
            # That Checkout opens on the ended plan's customer, so it is checked as the fee route checks it.
            # It is not a plan Checkout, so it is not remembered as the account's one in flight
            # (core.checkout_in_flight): the claim on the debt's row is what keeps it to one live session.
            async def still_theirs():
                await _refuse_fee_on_a_shared_customer(db, user, barn, fee_claim, client=client)
            await still_theirs()
            session = await _open_fee_only_checkout(db, client, fee_claim, metadata=session_metadata, origin=normalized_origin,
                                                    tax_price_id=price_id, is_live_session=is_live_session,
                                                    before_create=still_theirs)
            return {"url": session["url"], "session_id": session["id"], "tier": tier, "billing_cycle": cycle,
                    "trial_days": None, "fee_only": True}
        if source_conflict:
            if fee_claim:
                await release_checkout_fee(db, fee_claim, client=client)
            raise HTTPException(409, source_conflict.detail)
        if not fee_claim:
            debt = await barn_debt(db, barn["id"])
            if debt and debt["live_plan"]:
                # A plan is live and the old debt stands: nothing here may sell a second plan.
                raise HTTPException(409, debt_refusal(debt))
        if plan_in_force:
            # A plan is in force and what was claimed is not the fee alone (the debt's fee is billed elsewhere, or the
            # plan in force sits on another customer than the debt's): the fee goes back and no second plan is sold.
            if fee_claim:
                await release_checkout_fee(db, fee_claim, client=client)
            raise HTTPException(409, dict(PLAN_IN_FORCE))
        # What our rows can't show: a plan paid for whose webhook never landed. Unreadable counts as there.
        try:
            plan_unseen = await unseen_stripe_plan(db, barn["id"], customer_id, client=client)
        except Exception:
            logger.exception("subscriptions.checkout could not read the customer's plans")
            plan_unseen = True
        if plan_unseen:
            if fee_claim:
                await release_checkout_fee(db, fee_claim, client=client)
            raise HTTPException(503, PLAN_STILL_SETTING_UP)
        if fee_claim:
            await _tax_fee_line_like(db, client, fee_claim, price_id)
            checkout_params["line_items"].append(fee_claim["line_item"])
            # The claim's token lets a recovery find this session if it is never attached.
            checkout_params["metadata"] = {**session_metadata, **fee_claim["metadata"],
                                           "dunning_fee_claim": fee_claim["token"]}
            sub_data["metadata"].update(fee_claim["metadata"])
            checkout_params["expires_at"] = int((datetime.now(timezone.utc) + FEE_CHECKOUT_EXPIRES_AFTER).timestamp())
            # A promotion code could discount the fee; any discount on it is support's call (#960 review).
            checkout_params["allow_promotion_codes"] = False
        session = await _create_checkout_session(db, client, checkout_params, fee_claim)
        # From here the session exists, and a fee on it is attached to it. When the lines below withdraw the session
        # (it lost the race to be the one remembered, or a plan was stored meanwhile), nothing is put back by hand:
        # a session that expires unpaid leaves the fee owed, and the next Checkout's claim adds the line again
        # (core.dunning.claim_checkout_fee).
        if not await checkout_in_flight.remember(db, user=user, account=barn, session_id=session["id"],
                                                 plan_tier_code=tier, billing_cycle=cycle, wanted=wanted):
            # Another request for this account or this person remembered its session first (two tabs, or two
            # managers of one barn). This one's session is withdrawn, and the answer is the winner's if it is the
            # same offer; the winner's session is never expired from here.
            await checkout_in_flight.withdraw(client, session["id"])
            held = await checkout_in_flight.in_flight(db, client, user=user, account=barn, wanted=wanted, replace=False)
            if held:
                return answer(held)
            raise HTTPException(409, dict(checkout_in_flight.ANOTHER_OPEN))
        # Asked once more, now that the session exists: a plan stored for this account while Stripe was making it
        # (another payment's webhook landing in that window) was not there at the last look. The session is
        # withdrawn and forgotten and the request refused, as it would have been a moment later (CodeRabbit, 15 Nov
        # 2026). A plan stored after this line still meets an open session; that is the known limit.
        stored_meanwhile = await _stripe_plan_in_force(db, barn["id"])
        if stored_meanwhile:
            await checkout_in_flight.take_back(db, client, session["id"])
            raise HTTPException(409, dict(PLAN_IN_FORCE))
        # And the count, as after Stripe was read: a row stored in that window that is not in force (a plan still
        # incomplete, a free plan finalized in another tab) changes the count the trial was decided from, and this
        # session carries a trial the account no longer has (CodeRabbit on #1477, 15 Nov 2026).
        if await plans_ever_had(db, barn["id"]) != prior_total:
            await checkout_in_flight.take_back(db, client, session["id"])
            raise HTTPException(409, dict(checkout_in_flight.JUST_CONFIRMED))
        return {
            "url": session["url"],
            "session_id": session["id"],
            "tier": tier,
            "billing_cycle": cycle,
            "trial_days": trial_days,
        }

    # ------------------------------------------------------------------
    # Reinstatement fee, for a barn that keeps the plan it has (#960)
    # ------------------------------------------------------------------
    @router.post("/subscriptions/reinstatement-fee/checkout")
    async def reinstatement_fee_checkout(body: FeeCheckoutBody, user=Depends(get_current_user)):
        """Sells the fee and nothing else, so the button that says so can't do anything different. A store plan is
        no obstacle: this is not a second plan.

        The account is the one GET /subscriptions/me shows the debt for (_billing_account): the barn for its
        management, and for anyone else, or a manager asking for "own", their own account. A personal plan can end
        owing a fee like any other, and the barn its buyer stands in is never theirs to pay for."""
        from core.billing_access import require_not_minor
        from core.dunning import CheckoutFeeUnavailable, claim_checkout_fee, release_checkout_fee
        require_not_minor(user)
        barn, _subscription, _own = await _billing_account(db, user, body.scope)   # judges the scope itself
        await _require_may_bill(db, user, barn)
        normalized_origin = _validate_origin_or_400((body.origin_url or "").rstrip("/"))
        is_live_session = _require_stripe_session_guard("checkout")
        client = stripe_client(os.environ.get("STRIPE_API_KEY"))
        try:
            fee_claim = await claim_checkout_fee(db, barn["id"], client=client)
        except CheckoutFeeUnavailable as unavailable:
            raise _fee_unavailable(unavailable.held_for_seconds)
        if not fee_claim:
            raise HTTPException(409, "There is no reinstatement fee left to pay.")
        if not fee_claim["fee_only"]:
            await release_checkout_fee(db, fee_claim, client=client)
            raise HTTPException(409, "Your reinstatement fee is paid when you choose a plan.")
        # The Checkout opens on the customer the ended plan's row carries. On a person's own account that is
        # checked as the portal checks it: an old personal plan row can carry a barn's customer, and a Checkout on
        # it would show that account's billing details (CodeRabbit, #960). Nothing is sold, and the fee goes back.
        async def still_theirs():
            await _refuse_fee_on_a_shared_customer(db, user, barn, fee_claim, client=client)
        await still_theirs()
        # Any plan's price sets how the fee line is taxed: this barn may have no Stripe plan of its own.
        plans = await db.plans.find({"active": True}, {"_id": 0, "stripe_price_id_monthly": 1}).to_list(length=50)
        session = await _open_fee_only_checkout(
            db, client, fee_claim, origin=normalized_origin, is_live_session=is_live_session,
            tax_price_id=next((p["stripe_price_id_monthly"] for p in plans if p.get("stripe_price_id_monthly")), None),
            metadata={"barn_id": barn["id"], "billing_scope": barn.get("billing_scope") or "facility",
                      "account_type": barn.get("account_type") or "facility", "owner_user_id": user["id"],
                      "equinesync_managed": "true"},
            own_scope=body.scope == OWN_SCOPE, before_create=still_theirs)
        return {"url": session["url"], "session_id": session["id"]}

    # ------------------------------------------------------------------
    # Customer Portal
    # ------------------------------------------------------------------
    @router.post("/subscriptions/customer-portal")
    async def create_customer_portal(body: PortalBody, request: Request, user=Depends(get_current_user)):
        # A minor is refused first (inside _billing_account), as before.
        # Read-only resolver — portal does NOT need to mint a new barn row.
        # Existing Stripe customer is a prerequisite; if there's no barn or
        # no customer on it, return a clear 400.
        # Barn management opens the barn's portal, as before. Anyone else, and a manager asking for "own", opens the
        # portal for the plan on their own account, whatever their role or tier, and never the barn's.
        barn, sub, own = await _billing_account(db, user, body.scope)
        if own and not sub:
            # Nobody else has a portal to open: 403, as before. The denial is filed under the account they asked
            # about, their own, so a facility's audit readers do not see a member's refused attempt at their billing.
            require({**user, "barn_id": barn["id"]}, "barn:manage")
            raise HTTPException(403, NO_OWN_PLAN)  # a manager who asked for a plan of their own and has none
        if own and sub.get(_OWNER_UNCONFIRMED_MARK):
            raise HTTPException(409, dict(OWNER_UNCONFIRMED))
        # FD-2026-09-11-03: a store-sourced subscription is managed by the
        # store that sold it; the Stripe portal has nothing to show for it.
        if is_store_subscription(sub):
            raise HTTPException(409, {
                "code": "subscription_source_conflict",
                "active_provider": sub.get("billing_provider"),
                "manage_through": manage_through_for(sub),
                "message": f"This subscription is managed through {manage_through_for(sub)}.",
            })
        # The customer is the one on the account row just resolved, never an id carried on a subscription row (an
        # old personal plan row can carry a barn's customer).
        customer_id = barn.get("stripe_customer_id")
        if not customer_id:
            raise HTTPException(400, "No Stripe customer on file. Subscribe to a plan first.")
        if own and await billing_workspace.customer_on_another_account(db, customer_id, barn["id"]):
            # The same Stripe customer sits on another account: opening it could show that account's billing.
            # Own path only. A barn's portal is not held to this: the known legacy shape is a member's old personal
            # plan row carrying the BARN's customer, and that row must not lock the barn's managers out.
            raise HTTPException(409, dict(CUSTOMER_SHARED))
        return_origin = (body.origin_url or "").rstrip("/")
        if not return_origin:
            # Fall back to APP_BASE_URL when caller didn't supply one.
            return_origin = (os.environ.get("APP_BASE_URL") or "").rstrip("/")
        normalized_origin = _validate_origin_or_400(return_origin)
        _require_stripe_session_guard("portal")
        client = stripe_client(os.environ.get("STRIPE_API_KEY"))
        try:
            session = await asyncio.to_thread(client.v1.billing_portal.sessions.create, params={
                "customer": customer_id,
                "return_url": f"{normalized_origin}/billing/subscription",
            })
        except stripe.error.StripeError as ex:
            logger.exception("customer portal create failed")
            raise HTTPException(502, f"Could not open billing portal: {ex}")
        # One audit line per portal session opened: who, for which account, and whether it was their own or the
        # barn's. No Stripe id. It is filed under the account opened, so a person's own billing never shows in a
        # barn's audit view. Fail-open: a lost audit row must not keep someone from their billing.
        from core import audit
        await audit.record(action="billing.portal_opened", user=user, request=request, barn_id=barn["id"],
                           resource_type="billing_account", resource_id=barn["id"],
                           metadata={"scope": OWN_SCOPE if own else "barn"}, _db=db)
        return {"url": session["url"]}

    # ------------------------------------------------------------------
    # /subscriptions/me — barn-scoped current sub summary
    # ------------------------------------------------------------------
    @router.get("/subscriptions/me")
    async def get_my_subscription(scope: Optional[str] = None, user=Depends(get_current_user)):
        # Codex finding #2 + #5: read-only resolver, and strip raw Stripe IDs
        # from the default response. The UI only needs plan tier, status,
        # period, trial info, and entitlements snapshot.
        barn, sub, own = await _billing_account(db, user, scope)
        # PR F: the gate's answer for a person's own account, read once for the plan offered and the page's words.
        over = await _own_free_period_over(db, user, barn) if own else None
        account = await _own_account_view(db, user, barn, sub, free_period_over=over) if own else {"scope": "barn"}
        # 21g-a: the barn's plan was set up by someone whose account has since been deleted. Said to the barn's
        # management only (``own`` is False only for management reading the barn they manage), with no name.
        if not own and await plan_buyer_is_deleted(db, sub):
            account["plan_buyer_gone"] = True
        # What checkout would refuse, by the functions checkout itself asks: the page offers no Checkout button from
        # these answers, and keeps no rule of its own (independent review, 15 Nov 2026: judged from the pointed row's
        # status, the page offered buttons the server refused every time). ``stripe_plan_in_force`` is about the
        # account shown; ``plan_in_force_tiers`` is every tier a press would be refused for, whichever account it bills.
        shown = await _stripe_plan_in_force(db, barn["id"])
        extra = {"stripe_plan_in_force": shown,
                 "plan_in_force_tiers": await _tiers_a_plan_in_force_refuses(db, user, {barn["id"]: shown}),
                 "checkout_open": _checkout_open()}
        # #960: what an ended plan still owes, for whoever may pay it. Nothing is added when nothing is owed. It is the
        # debt of the account just resolved: the barn for its management, a person's own account for everyone else.
        from core.dunning import barn_debt
        debt = await barn_debt(db, barn["id"], fresh_links=True)
        if debt and await billing_workspace.may_bill_barn(db, user, barn.get("id")):
            extra["debt"] = {"fee_cents": debt["fee_cents"], "fee_next_cents": debt["fee_next_cents"],
                             "fee_confirmed": debt["fee_confirmed"], "balance_cents": debt["balance_cents"],
                             "invoice_urls": debt["invoice_urls"], "fee_only": debt["live_plan"],
                             "tax_at_checkout": _tax_added_at_checkout(_live_key_in_use()),
                             "fee_billed_elsewhere": debt["fee_billed_elsewhere"],
                             **({"fee_billed_elsewhere_words": debt["fee_billed_elsewhere_words"]}
                                if debt["fee_billed_elsewhere"] else {})}
        # PR F: what the page says about a free period, from the gate's answer and the notice rules
        # (core/free_period_notices.billing_page_notice). Nothing is added when there is nothing to say, or with
        # FINANCE_FEATURES lacking free_period.
        from core.free_period_notices import billing_page_notice
        notice = await billing_page_notice(db, user, sub, ended=over)
        if notice:
            extra["free_period_notice"] = notice
        if not sub:
            return {"barn_id": barn["id"], "subscription": None, "account": account, **extra}
        # An allowlist, not a list of what to strip: the row's own id IS the raw Stripe subscription id, and rows
        # carry provider ids, account and buyer ids, and who comped or voided a plan and why.
        safe = {k: sub[k] for k in SUBSCRIPTION_VIEW_FIELDS if k in sub}
        # FD-2026-09-11-03: tell the UI which source manages this subscription
        # so the web app shows "managed through the App Store / Google Play"
        # instead of the Stripe portal for store-sourced rows.
        safe["billing_provider"] = subscription_provider(sub)
        safe["manage_through"] = manage_through_for(sub)
        return {"barn_id": barn["id"], "subscription": safe, "account": account, **extra}

    # ------------------------------------------------------------------
    # Webhook — 15.A scope: ONLY checkout.session.completed handled.
    # ------------------------------------------------------------------
    @router.post("/webhook/stripe-subscriptions")
    async def stripe_subscriptions_webhook(request: Request):
        payload = await request.body()
        sig = request.headers.get("Stripe-Signature")
        secret = os.environ.get("STRIPE_WEBHOOK_SECRET")
        api_key = os.environ.get("STRIPE_API_KEY")
        if not api_key and _is_production():
            raise HTTPException(500, "STRIPE_API_KEY is required in production.")

        if secret:
            try:
                # construct_webhook_event scopes the key to a client instance
                # rather than mutating the global Stripe API key (per
                # core/stripe_client.py's own design). Its return value may be
                # a StripeObject (real SDK) or a plain dict (test doubles);
                # normalize to dict-like either way.
                ev_obj = construct_webhook_event(
                    payload=payload,
                    sig_header=sig,
                    secret=secret,
                    api_key=api_key,
                )
                if isinstance(ev_obj, dict):
                    event = ev_obj
                elif hasattr(ev_obj, "to_dict"):
                    event = ev_obj.to_dict()
                elif hasattr(ev_obj, "_to_dict_recursive"):
                    event = ev_obj._to_dict_recursive()
                else:
                    event = dict(ev_obj)
            except Exception as ex:
                logger.warning("stripe-subscriptions webhook signature invalid: %s", ex)
                raise HTTPException(400, "Invalid webhook signature.")
        else:
            if _is_production():
                # 15.A guard: prod must have a signing secret. Fail-fast.
                raise HTTPException(500, "STRIPE_WEBHOOK_SECRET is required in production.")
            try:
                event = __import__("json").loads(payload or b"{}")
            except Exception as ex:
                logger.warning("stripe-subscriptions webhook parse failed (dev): %s", ex)
                raise HTTPException(400, "Invalid webhook payload.")

        event_type = event.get("type") or ""

        # 15.B: status-gated idempotency model in subscriptions_webhook_handlers.
        # The dispatcher handles billing_events insert/update, idempotent
        # short-circuit, retry replay, stale-lock reclaim, and the 10 handler
        # groups (11 Stripe event types). It raises HTTPException(502) on
        # transient Stripe failures so Stripe will redeliver.
        from routes.subscriptions_webhook_handlers import process_event
        from fastapi.responses import JSONResponse
        status_code, body = await process_event(db, event)
        return JSONResponse(status_code=status_code, content=body)

    return router

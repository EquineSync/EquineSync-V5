"""Phase 15.E — Platform-admin Billing Dashboard backend.

Gated by the narrowest existing admin capability (`admin:access` = ``{"admin"}``).
All endpoints are read-only operational/observability surfaces over the existing
Phase 15.A–D collections (`subscriptions`, `subscription_invoices`,
`billing_events`, `subscription_email_log`). The sole write is the
role-elevation action, which is audited via `core.audit.record` with minimal
metadata per the 15.E guardrail (`from_role`, `to_role`, `barn_id`,
`created_barn`).

Strict guardrails honoured:
* No edits to `routes/subscriptions.py`, `routes/subscriptions_webhook_handlers.py`,
  `routes/billing.py`, `routes/recurring_charges.py`, legacy `invoices`.
* No new external SDKs.
* No new email sends — only READS from `subscription_email_log`.
"""
from __future__ import annotations

import os
import re
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field

from core.account_memberships import backfill_account_memberships_from_users
from core.audit import record as audit_record
from core.barn_joining import WORKSPACE_BARN, in_private_workspace
from core.recurring_revenue import (  # P01-F
    CATALOG_CURRENCY, CONTRACT_VERSION, PROVISIONAL_LABEL,
    classify_subscription, compute_recurring_revenue, headline_cents, load_plans_by_tier, load_subscriptions,
)
from core.store_subscriptions import is_store_subscription, manage_through_for, subscription_provider
from core.permissions import require, require_capability, require_platform_role
from core import privileged_session

# Statuses that imply revenue-committed subscriptions (committed MRR).
# P01-F (D-06): the recurring-value definition both admin surfaces report.
MRR_DEFINITION = ("active subscriptions' net recurring value (after recurring discounts), "
                  "monthly-equivalent, half-up per subscription, actual amounts only, per currency; "
                  "trials and cancelled excluded; past-due separate; catalog estimates separate; "
                  "unknown disclosed, never summed")

COMMITTED_STATUSES = ("active", "trialing", "past_due")
# Statuses that imply cash-collecting subscriptions today (active MRR).
ACTIVE_STATUSES = ("active", "past_due")

# Webhook idempotency rows we consider "stuck" when older than the threshold.
RETRY_STATUSES = ("retry_502", "metadata_missing_retryable")

# Subscription-email rows we surface as stuck (no time threshold needed —
# permanent_failure is by definition done retrying).
PERMANENT_FAIL_STATUS = "permanent_failure"

DEFAULT_STUCK_MINUTES = 10

# Phase 15.E round-2 blocker #1 — backend allowlist for the role-elevation
# endpoint. Frontend already filters the button, but the API itself must
# enforce. `barn_manager` is included only to keep the idempotent no-op
# branch reachable; anything else (admin, horse_owner, rider,
# veterinarian, farrier, etc.) is rejected with 409.
ELEVATION_ELIGIBLE_ROLES = frozenset({
    "barn_owner", "trainer", "service_provider",
    "barn_manager",  # idempotent no-op only
})

# Phase 15.E round-2 should-fix #4 — admin search is regex-injected into
# Mongo. Even though the endpoint is admin-gated, we escape + length-cap
# `q` to match the hardening shape of `/admin/barns`.
SEARCH_MAX_LEN = 80


def _safe_regex(q: Optional[str]) -> Optional[str]:
    """Length-capped, regex-escaped substring search pattern. Returns None if
    `q` is empty/whitespace so callers can short-circuit."""
    if not q:
        return None
    trimmed = q.strip()[:SEARCH_MAX_LEN]
    if not trimmed:
        return None
    return re.escape(trimmed)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _stuck_threshold_minutes() -> int:
    """Env-configurable stuck threshold, default 10 min (decision #3b)."""
    try:
        return int(os.environ.get("STUCK_BILLING_EVENTS_MINUTES",
                                  str(DEFAULT_STUCK_MINUTES)))
    except ValueError:
        return DEFAULT_STUCK_MINUTES


def _monthly_equivalent_cents(sub: Dict[str, Any],
                              plans_by_tier: Optional[Dict[str, Dict[str, Any]]] = None) -> int:
    """Legacy helper (pre-P01-F signature, kept for `test_six_month_billing_cycle`).

    P01-F: delegates to the one contract in `core/recurring_revenue.py` for the
    value and the catalog fallback, and keeps this helper's historical
    "0 when unknown" return. No admin surface reads it any more: the surfaces
    report an unknown row as unknown (`None` with its reasons), never 0.
    Rows passed here carry no currency / discount / live-mode evidence, so the
    contract is asked for the value basis only (`_value_only=True`).
    """
    verdict = _contract_value(sub, plans_by_tier)
    if verdict["basis"] in ("actual", "zero", "catalog_estimate"):
        return int(verdict["monthly_equivalent_cents"])
    return 0


def _contract_value(sub: Dict[str, Any], plans_by_tier: Optional[Dict[str, Dict[str, Any]]]) -> Dict[str, Any]:
    """The per-row value of the shared contract with the evidence this legacy
    caller cannot supply (currency, discount, live mode) treated as the
    catalog's: used only by `_monthly_equivalent_cents` above."""
    legacy = dict(sub)
    legacy.setdefault("currency", CATALOG_CURRENCY)
    legacy.setdefault("recurring_discount_cents", 0)
    legacy.setdefault("provider_livemode", True)
    legacy.setdefault("status", "active")
    return classify_subscription(legacy, plans_by_tier)


async def _load_plans_by_tier(db) -> Dict[str, Dict[str, Any]]:
    """Load the seeded plan catalog into ``{tier_code: plan}`` through the
    shared contract's projection (P01-F). Per-request only."""
    return await load_plans_by_tier(db)


def _public_sub(sub: Dict[str, Any], *, owner_email: Optional[str] = None,
                barn_name: Optional[str] = None,
                plans_by_tier: Optional[Dict[str, Dict[str, Any]]] = None,
                ) -> Dict[str, Any]:
    """Projection of a `subscriptions` row safe to return to admins.

    FD-2026-09-11-03: names the source that sold the subscription. A store
    row's ``subscription_id`` is its own row id (``store_<account>``); its
    store product id and environment are shown, never a store transaction
    identifier.
    """
    provider = subscription_provider(sub)
    verdict = classify_subscription(sub, plans_by_tier)
    return {
        "subscription_id": sub.get("stripe_subscription_id") or sub.get("id"),
        "billing_provider": provider,
        "purchase_platform": sub.get("purchase_platform"),
        "store": sub.get("store"),
        "store_product_id": sub.get("store_product_id"),
        "store_environment": sub.get("store_environment"),
        "manage_through": manage_through_for(sub),
        "store_managed": is_store_subscription(sub),
        "stripe_actions_available": provider == "stripe",
        "barn_id": sub.get("barn_id"),
        "barn_name": barn_name,
        "owner_user_id": sub.get("owner_user_id"),
        "owner_email": owner_email,
        "plan_tier_code": sub.get("plan_tier_code"),
        "status": sub.get("status"),
        "billing_cycle": sub.get("billing_cycle"),
        "amount_cents": sub.get("amount_cents"),
        "currency": sub.get("currency"),
        # P01-F (D-06): the shared contract's verdict for this row. The value is
        # None when the row's recurring value is unknown; `recurring` names the
        # basis (actual / zero / catalog_estimate / unknown) and the reasons.
        "monthly_equivalent_cents": verdict["monthly_equivalent_cents"],
        "recurring": {"basis": verdict["basis"], "currency": verdict["currency"],
                      "unknown_reasons": verdict["unknown_reasons"], "contract": CONTRACT_VERSION},
        "current_period_start": sub.get("current_period_start"),
        "current_period_end": sub.get("current_period_end"),
        "trial_end": sub.get("trial_end"),
        "cancel_at_period_end": sub.get("cancel_at_period_end"),
        "created_at": sub.get("created_at"),
        "updated_at": sub.get("updated_at"),
    }


# ---------------------------------------------------------------------------
# Pydantic models
# ---------------------------------------------------------------------------

class GrantFacilityAccessBody(BaseModel):
    barn_id: Optional[str] = Field(None, description="Existing barn id to assign.")
    create_new_barn: bool = Field(False, description="When true, create a new barn for this user.")
    new_barn_name: Optional[str] = Field(None, description="Required when create_new_barn=true.")


# ---------------------------------------------------------------------------
# Router builder
# ---------------------------------------------------------------------------

# Audit X3 (2 Oct 2026): these routes read every barn's subscriptions, revenue
# and barn list. They were gated on the BARN role "admin" (admin:access), so
# any barn's admin read every other barn. Platform roles only.
_PLATFORM_BILLING_READ = ("super_admin", "platform_admin", "billing_admin", "support_admin", "read_only_auditor")


def build_router(*, db, get_current_user):
    router = APIRouter(
        dependencies=[Depends(require_capability("admin:access", get_current_user))]
    )

    # =====================================================================
    # A. Headline metrics
    # =====================================================================
    @router.get("/admin/billing/overview")
    async def overview(user=Depends(get_current_user)):
        require_platform_role(user, *_PLATFORM_BILLING_READ)
        plans_by_tier = await _load_plans_by_tier(db)
        # Aggregate counts by status — single pass over subscriptions.
        # NOTE (round-2 blocker #2): project plan_tier_code + billing_cycle
        # in addition to amount_cents because MRR falls back to the plan
        # catalog when amount_cents is absent (which is the production
        # default — 15.B handlers don't write amount_cents).
        # P01-F (D-06): one calculation shared with the portal KPI. Population
        # is resolved per row from its billing workspace (D-01c near-term rule,
        # R-461-02); the purchaser is not read.
        # R-461-07: the inventory is exhausted, never a capped first page.
        subs = await load_subscriptions(db)
        recurring, _rows = await compute_recurring_revenue(db, subs=subs, plans_by_tier=plans_by_tier)

        status_counts: Dict[str, int] = {}
        tier_counts: Dict[str, int] = {}
        now = datetime.now(timezone.utc)
        seven_days = now + timedelta(days=7)
        trials_ending_7d = 0

        for s in subs:
            status = s.get("status")
            status_counts[status] = status_counts.get(status, 0) + 1
            tier = s.get("plan_tier_code")
            if tier:
                tier_counts[tier] = tier_counts.get(tier, 0) + 1
            if status == "trialing":
                te = s.get("trial_end")
                if te:
                    try:
                        te_dt = datetime.fromisoformat(str(te).replace("Z", "+00:00"))
                        if now <= te_dt <= seven_days:
                            trials_ending_7d += 1
                    except Exception:
                        pass

        threshold = _stuck_threshold_minutes()
        threshold_iso = (now - timedelta(minutes=threshold)).isoformat()
        stuck_events_count = await db.billing_events.count_documents({
            "processing_status": {"$in": list(RETRY_STATUSES)},
            "updated_at": {"$lt": threshold_iso},
        })
        stuck_emails_count = await db.subscription_email_log.count_documents({
            "status": PERMANENT_FAIL_STATUS,
        })

        return {
            "totals": {
                "subscriptions": len(subs),
                "by_status": status_counts,
                "by_tier": tier_counts,
            },
            "mrr": {
                # P01-F (D-06): the subtotal supported by actual amounts, USD,
                # active subscriptions only; past-due separately. Estimates,
                # unknown rows, other currencies and population coverage are
                # in `recurring_revenue`. The former `committed_monthly_cents`
                # (active + trialing + past_due) is superseded: trials are
                # excluded and past-due is never in the active subtotal.
                "active_monthly_cents": headline_cents(recurring, CATALOG_CURRENCY, "active"),
                "past_due_monthly_cents": headline_cents(recurring, CATALOG_CURRENCY, "past_due"),
                "currency": CATALOG_CURRENCY,
                "definition": MRR_DEFINITION,
                "label": PROVISIONAL_LABEL,
            },
            "recurring_revenue": recurring,
            "trials_ending_7d": trials_ending_7d,
            "stuck": {
                "billing_events": stuck_events_count,
                "subscription_emails": stuck_emails_count,
                "threshold_minutes": threshold,
            },
        }

    # =====================================================================
    # B. Subscriptions table — paginated + filtered + searchable
    # =====================================================================
    @router.get("/admin/billing/subscriptions")
    async def list_subscriptions(
        status: Optional[str] = Query(None),
        tier: Optional[str] = Query(None),
        q: Optional[str] = Query(None, max_length=SEARCH_MAX_LEN,
                                 description="Search by owner email or barn id"),
        page: int = Query(1, ge=1),
        page_size: int = Query(25, ge=1, le=100),
        user=Depends(get_current_user),
    ):
        require_platform_role(user, *_PLATFORM_BILLING_READ)
        plans_by_tier = await _load_plans_by_tier(db)

        # Round-2 should-fix #4: cap + escape the regex before any Mongo
        # use. Even though this is admin-gated, untrusted regex syntax
        # could DoS the index or surprise the operator.
        safe_q = _safe_regex(q)
        owner_ids_from_search: Optional[List[str]] = None
        if safe_q is not None:
            matched_users = await db.users.find(
                {"email": {"$regex": safe_q, "$options": "i"}},
                {"_id": 0, "id": 1},
            ).to_list(length=500)
            owner_ids_from_search = [u["id"] for u in matched_users]

        flt: Dict[str, Any] = {}
        if status:
            flt["status"] = status
        if tier:
            flt["plan_tier_code"] = tier
        if owner_ids_from_search is not None and safe_q is not None:
            # Match either owner email match OR barn_id contains q (escaped).
            flt["$or"] = [
                {"owner_user_id": {"$in": owner_ids_from_search}},
                {"barn_id": {"$regex": safe_q, "$options": "i"}},
            ]

        total = await db.subscriptions.count_documents(flt)
        cursor = (db.subscriptions
                  .find(flt, {"_id": 0})
                  .sort([("created_at", -1)])
                  .skip((page - 1) * page_size)
                  .limit(page_size))
        subs = await cursor.to_list(length=page_size)

        # Hydrate owner email + barn name in a small batch lookup.
        owner_ids = list({s.get("owner_user_id") for s in subs if s.get("owner_user_id")})
        barn_ids = list({s.get("barn_id") for s in subs if s.get("barn_id")})
        users_by_id: Dict[str, str] = {}
        if owner_ids:
            async for u in db.users.find(
                {"id": {"$in": owner_ids}}, {"_id": 0, "id": 1, "email": 1}):
                users_by_id[u["id"]] = u.get("email")
        barns_by_id: Dict[str, str] = {}
        if barn_ids:
            async for b in db.barns.find(
                {"id": {"$in": barn_ids}}, {"_id": 0, "id": 1, "name": 1}):
                barns_by_id[b["id"]] = b.get("name") or b.get("id")

        items = [
            _public_sub(s,
                        owner_email=users_by_id.get(s.get("owner_user_id")),
                        barn_name=barns_by_id.get(s.get("barn_id")),
                        plans_by_tier=plans_by_tier)
            for s in subs
        ]
        return {
            "items": items,
            "page": page, "page_size": page_size, "total": total,
        }

    # =====================================================================
    # C. Subscription drill-in — read-only
    # =====================================================================
    @router.get("/admin/billing/subscriptions/{subscription_id}")
    async def subscription_detail(subscription_id: str,
                                  user=Depends(get_current_user)):
        require_platform_role(user, *_PLATFORM_BILLING_READ)
        plans_by_tier = await _load_plans_by_tier(db)
        sub = await db.subscriptions.find_one(
            {"stripe_subscription_id": subscription_id}, {"_id": 0})
        if not sub:
            # FD-2026-09-11-03: store rows have no Stripe id; they are
            # addressed by their own row id.
            sub = await db.subscriptions.find_one({"id": subscription_id}, {"_id": 0})
        if not sub:
            raise HTTPException(404, "Subscription not found")

        # Owner email + barn name
        owner_email = None
        if sub.get("owner_user_id"):
            owner = await db.users.find_one(
                {"id": sub["owner_user_id"]}, {"_id": 0, "email": 1})
            owner_email = (owner or {}).get("email")
        barn_name = None
        if sub.get("barn_id"):
            barn = await db.barns.find_one(
                {"id": sub["barn_id"]}, {"_id": 0, "name": 1})
            barn_name = (barn or {}).get("name") or sub["barn_id"]

        # Last 5 invoices for this subscription (15.B schema → field is
        # `subscription_id`).
        invoices = await db.subscription_invoices.find(
            {"subscription_id": subscription_id}, {"_id": 0},
        ).sort([("created_at", -1)]).limit(5).to_list(length=5)

        # ---------- billing_events: enriched lookup (round-2 should-fix #3) ----------
        # 15.B writes `billing_events.object_id` derived from the Stripe event
        # payload, NOT a normalised `subscription_id`. So a naive
        # `find({"subscription_id": ...})` produced empty results for real
        # production rows. We enrich the query to surface the events whose
        # `object_id` references THIS subscription, any of its invoices, or
        # its Stripe customer — which is what the operator actually wants
        # in the "Recent webhook events" panel.
        invoice_ids = [
            i.get("stripe_invoice_id") or i.get("id")
            for i in invoices if (i.get("stripe_invoice_id") or i.get("id"))
        ]
        object_ids = {subscription_id, *invoice_ids}
        customer_id = sub.get("stripe_customer_id")
        if customer_id:
            object_ids.add(customer_id)
        events_filter = {
            "$or": [
                {"object_id": {"$in": list(object_ids)}},
                # Belt-and-braces: also include rows where some future
                # writer normalised a `subscription_id` column.
                {"subscription_id": subscription_id},
            ]
        }
        events = await db.billing_events.find(
            events_filter, {"_id": 0},
        ).sort([("created_at", -1)]).limit(10).to_list(length=10)

        # Last 10 email log rows.
        emails = await db.subscription_email_log.find(
            {"subscription_id": subscription_id}, {"_id": 0},
        ).sort([("updated_at", -1)]).limit(10).to_list(length=10)

        return {
            "subscription": _public_sub(sub, owner_email=owner_email,
                                        barn_name=barn_name,
                                        plans_by_tier=plans_by_tier),
            "invoices": invoices,
            "billing_events": events,
            "email_log": emails,
        }

    # =====================================================================
    # D. Stuck billing_events
    # =====================================================================
    @router.get("/admin/billing/stuck-events")
    async def stuck_events(user=Depends(get_current_user)):
        require_platform_role(user, *_PLATFORM_BILLING_READ)
        threshold = _stuck_threshold_minutes()
        threshold_iso = (datetime.now(timezone.utc)
                         - timedelta(minutes=threshold)).isoformat()
        rows = await db.billing_events.find(
            {"processing_status": {"$in": list(RETRY_STATUSES)},
             "updated_at": {"$lt": threshold_iso}},
            {"_id": 0},
        ).sort([("updated_at", 1)]).limit(100).to_list(length=100)
        return {"threshold_minutes": threshold, "items": rows}

    # =====================================================================
    # E. Stuck subscription emails
    # =====================================================================
    @router.get("/admin/billing/stuck-emails")
    async def stuck_emails(user=Depends(get_current_user)):
        require_platform_role(user, *_PLATFORM_BILLING_READ)
        rows = await db.subscription_email_log.find(
            {"status": PERMANENT_FAIL_STATUS}, {"_id": 0},
        ).sort([("updated_at", -1)]).limit(50).to_list(length=50)
        return {"items": rows}

    # =====================================================================
    # F. Role-elevation: grant facility access
    # =====================================================================
    @router.get("/admin/barns")
    async def list_barns(q: Optional[str] = Query(None, max_length=SEARCH_MAX_LEN),
                         user=Depends(get_current_user)):
        """Tiny admin-only list endpoint feeding the 'Grant facility access'
        picker. Read-only; returns up to 200 barns with id+name only. No PII.
        """
        require_platform_role(user, *_PLATFORM_BILLING_READ)
        flt: Dict[str, Any] = {}
        safe_q = _safe_regex(q)
        if safe_q is not None:
            flt["$or"] = [
                {"id":   {"$regex": safe_q, "$options": "i"}},
                {"name": {"$regex": safe_q, "$options": "i"}},
            ]
        rows = await db.barns.find(
            flt, {"_id": 0, "id": 1, "name": 1},
        ).sort([("name", 1)]).limit(200).to_list(length=200)
        return {"items": rows}

    @router.post("/admin/users/{user_id}/grant-facility-access")
    async def grant_facility_access(user_id: str,
                                    body: GrantFacilityAccessBody,
                                    request: Request,
                                    user=Depends(get_current_user)):
        # Audit X2: this promotes a user to manager of any barn and can create
        # barns; it is a platform action, never a barn admin's.
        require_platform_role(user, "super_admin", "platform_admin")
        privileged_session.enforce_step_up(user)  # P01-D (D-03 (4)): sensitive action, step-up

        target = await db.users.find_one(
            {"id": user_id}, {"_id": 0, "password_hash": 0})
        if not target:
            raise HTTPException(404, "User not found.")

        # Decision #2 — must be approved first.
        if target.get("role_status") != "approved":
            raise HTTPException(
                409,
                f"User must be approved before facility access is granted "
                f"(current: {target.get('role_status') or 'unknown'}).",
            )

        from_role = target.get("role")

        # Round-2 blocker #1: backend allowlist for eligible roles. The
        # frontend already filters the button, but the API itself must
        # also reject (otherwise an admin curl could promote a
        # `horse_owner` or `rider` to `barn_manager`).
        if from_role not in ELEVATION_ELIGIBLE_ROLES:
            raise HTTPException(
                409,
                f"Role '{from_role}' is not eligible for facility-access "
                f"elevation. Eligible roles: "
                f"{sorted(ELEVATION_ELIGIBLE_ROLES - {'barn_manager'})}.",
            )

        # Idempotent — if already a barn_manager we just no-op.
        if from_role == "barn_manager" and target.get("barn_id"):
            if in_private_workspace(target):
                # Granted before this route moved accounts into the barn: finish
                # that move now (barn_id is already the barn) and refresh the mirror.
                await db.users.update_one({"id": user_id}, {"$set": {"workspace": WORKSPACE_BARN}})
                await backfill_account_memberships_from_users(db, users=[{**target, "workspace": WORKSPACE_BARN}])
            return {
                "ok": True, "noop": True,
                "from_role": from_role, "to_role": from_role,
                "barn_id": target.get("barn_id"),
            }

        # Decision #1d — pick existing OR create new, but never silently
        # elevate without a barn context. Validate body.
        if not body.barn_id and not body.create_new_barn:
            raise HTTPException(
                400,
                "Supply either `barn_id` (existing) or set `create_new_barn=true` with `new_barn_name`.",
            )
        if body.barn_id and body.create_new_barn:
            raise HTTPException(
                400,
                "Pick one: either an existing `barn_id` or `create_new_barn`, not both.",
            )

        created_barn = False
        barn_id: str
        if body.create_new_barn:
            name = (body.new_barn_name or "").strip()
            if not name:
                raise HTTPException(
                    400, "`new_barn_name` is required when creating a new barn.")
            barn_id = f"barn_{uuid.uuid4().hex[:10]}"
            await db.barns.insert_one({
                "id": barn_id,
                "name": name,
                "created_at": _now_iso(),
                "created_by": user.get("id"),
                "source": "admin_grant_facility_access",
            })
            created_barn = True
        else:
            existing = await db.barns.find_one(
                {"id": body.barn_id}, {"_id": 0, "id": 1})
            if not existing:
                raise HTTPException(404, "Barn not found.")
            barn_id = body.barn_id  # type: ignore[assignment]

        new_role = "barn_manager"
        update: Dict[str, Any] = {
            "role": new_role,
            "barn_id": barn_id,
            "facility_access_granted_at": _now_iso(),
            "facility_access_granted_by": user.get("id"),
        }
        # An account still in its private workspace moves into the barn, as
        # joining one does (FD-2026-10-05-47).
        if in_private_workspace(target):
            update.update({"workspace": WORKSPACE_BARN, "previous_workspace_id": target.get("barn_id")})
        await db.users.update_one({"id": user_id}, {"$set": update})
        # Refresh the membership mirror now, not at the next restart, so
        # membership-based checks and cohorts see the person in the new barn.
        await backfill_account_memberships_from_users(db, users=[{**target, **update}])

        # Audit — minimal metadata per 15.E guardrail. NO email/name values.
        await audit_record(
            action="admin.grant_facility_access",
            user=user,
            request=request,
            resource_type="user",
            resource_id=user_id,
            outcome="success",
            status_code=200,
            metadata={
                "from_role": from_role,
                "to_role": new_role,
                "barn_id": barn_id,
                "created_barn": created_barn,
            },
        )

        return {
            "ok": True,
            "from_role": from_role,
            "to_role": new_role,
            "barn_id": barn_id,
            "created_barn": created_barn,
        }

    return router

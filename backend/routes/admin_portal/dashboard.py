"""routes/admin_portal/dashboard.py — Phase Admin-7A.2b per-surface
split of the locked Admin-1..6 surface.

Behaviour is byte-identical to the previous in-`portal.py` block —
this file lifts the route handler(s) (and surface-specific helpers /
constants) into a dedicated module that `portal.py::build_router`
calls via `register(router, ctx)`.

Locked behaviour (no role / route / audit / response changes). The
route map preservation invariant from `test_admin_portal_admin7a.py`
guarantees the surface keeps registering under the same paths +
methods.
"""
from __future__ import annotations

import asyncio
import logging
import re as _re_module
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Set

from bson import ObjectId
from bson.errors import InvalidId
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field

from core import audit, platform_authority, privileged_session

from ._observations import MetricSet
from core.recurring_revenue import compute_recurring_revenue, headline_cents  # P01-F
from core.permissions import (
    PLATFORM_ROLES,
    platform_role,
    require_platform_role,
)

from ._helpers import (
    SECTION_CAPABILITIES,
    _FACILITY_WRITER_ROLES,
    _sections_for,
    _ACTIVITY_PREFIXES,
    _ACTIVITY_EXCLUDE_PREFIXES,
    _METADATA_SCRUB_KEYS,
    _redact_stripe_in_string,
    _scrub_metadata,
    _scrub_metadata_value,
    _scrub_text,
    _admin_ref,
    _resolve_admin_ref,
    _attach_admin_ref,
    _strip_keys,
)


logger = logging.getLogger(__name__)
# --------------------------------------------------------------------
# Module-level constants + helpers (lifted from portal.py).
# --------------------------------------------------------------------
_KPI_CACHE: Dict[str, Any] = {"ts": 0.0, "data": None}
_KPI_CACHE_TTL_S = 30
_KPI_LOCK = asyncio.Lock()


def _seven_days_ago_iso() -> str:
    return (datetime.now(timezone.utc) - timedelta(days=7)).isoformat()


# Per-founder direction: MRR is BOOKED recurring revenue (active only).
# Trialing is shown separately on the dashboard, not added to MRR.
# P01-F (D-06, 15 Oct 2026): the calculation itself lives in
# core/recurring_revenue.py and is shared with routes/admin_billing.py.
_MRR_STATUSES = ("active",)
_MRR_DEFINITION = ("active subscriptions' net recurring value (after recurring discounts), "
                   "monthly-equivalent, half-up per subscription, actual USD amounts only; trials and "
                   "cancelled excluded; past-due, catalog estimates, unknown rows, other currencies and "
                   "population coverage in recurring_revenue")

# `_ACTIVITY_PREFIXES` and `_ACTIVITY_EXCLUDE_PREFIXES` are imported
# from `_helpers.py` (Admin-7A.2a).  The Admin-7B exclude entries that
# previously were appended further down in this file now live inline
# in `_helpers.py::_ACTIVITY_EXCLUDE_PREFIXES`.


# ----------------------------------------------------------------------
# Admin-3 — user management role matrix + helpers
# ----------------------------------------------------------------------
# Per the founder-approved Admin-3 plan:
#   super_admin     : full mutation access
#   platform_admin  : full mutation access, EXCEPT cannot touch super_admin
#   support_admin   : request-info only (read-only otherwise)
#   billing_admin   : read-only

def _matches_activity_allowlist(action: str) -> bool:
    a = (action or "").lower()
    return any(a.startswith(p) for p in _ACTIVITY_PREFIXES)



_KPI_NAMES = (
    "users_total", "users_new_7d", "facilities_total", "facilities_new_7d", "horses_total", "horses_new_7d",
    "subs_active", "subs_trialing", "subs_past_due", "approvals_pending",
)


async def _compute_kpis(db) -> Dict[str, Any]:
    """Pull the 8 live KPIs + 7-day trend values from local collections.

    Each query is independent; we use asyncio.gather to parallelise.
    A metric that could not be read is reported as ``None`` (the UI shows
    "unavailable"), never as 0, and is named in ``_unavailable`` with the
    coverage in ``_coverage`` (ADM-009, P01-G). The dashboard never 500s over
    a single missing collection."""
    seven_days_ago = _seven_days_ago_iso()
    ms = MetricSet(logger, "admin.portal.kpi")

    async def _mrr() -> Dict[str, Any]:
        # P01-F (D-06 / D-01c): the shared contract. Every subscription is read
        # and classified; population is derived from the owner and workspace.
        # A read failure propagates to MetricSet (unavailable, never 0).
        summary, _rows = await compute_recurring_revenue(db)
        return summary

    results = await asyncio.gather(
        ms.get("users_total", db.users.count_documents({})),
        ms.get("users_new_7d", db.users.count_documents({"created_at": {"$gte": seven_days_ago}})),
        ms.get("facilities_total", db.barns.count_documents({})),
        ms.get("facilities_new_7d", db.barns.count_documents({"created_at": {"$gte": seven_days_ago}})),
        ms.get("horses_total", db.horses.count_documents({})),
        ms.get("horses_new_7d", db.horses.count_documents({"created_at": {"$gte": seven_days_ago}})),
        ms.get("subs_active", db.subscriptions.count_documents({"status": "active"})),
        ms.get("subs_trialing", db.subscriptions.count_documents({"status": "trialing"})),
        ms.get("subs_past_due", db.subscriptions.count_documents({"status": "past_due"})),
        ms.get("approvals_pending", db.users.count_documents({"role_status": "pending_review"})),
        ms.get("mrr_cents", _mrr()),
    )

    def _v(idx: int) -> Optional[int]:
        return int(results[idx]) if results[idx] is not None else None

    payload: Dict[str, Any] = {name: _v(i) for i, name in enumerate(_KPI_NAMES)}
    recurring = results[len(_KPI_NAMES)]
    # The headline is the USD active subtotal supported by actual amounts
    # (a genuine 0 when there is none); the full contract summary sits beside
    # it; both are null when the read failed.
    payload["mrr_cents"] = headline_cents(recurring) if recurring is not None else None
    payload["recurring_revenue"] = recurring
    payload["mrr_definition"] = _MRR_DEFINITION
    payload.update(ms.meta())
    return payload




def register(router, ctx) -> None:
    """Register this surface's routes onto `router` with the
    shared `ctx` (db, get_current_user, plus any cross-surface
    helpers needed by this surface)."""
    db = ctx.db
    get_current_user = ctx.get_current_user

    @router.get("/admin/portal/me")
    async def portal_me(request: Request, user=Depends(get_current_user)):
        """Returns the caller's platform role + the sections they can enter.

        403 + audit denial if the user has no platform_role. The shape is
        small and contains no Stripe/billing/PHI data — safe to call
        often from the frontend layout.
        """
        require_platform_role(user)
        role = platform_role(user)
        await audit.record(
            action="admin.portal.me",
            user=user, request=request,
            resource_type="admin_portal", resource_id="me",
            outcome="success", status_code=200,
            metadata={"platform_role": role},
        )
        return {
            "platform_role": role,
            "platform_roles_known": sorted(PLATFORM_ROLES),
            "sections": _sections_for(role),
            "section_capabilities": SECTION_CAPABILITIES,
            # Phase Admin-4b (additive): per-surface mutation capabilities.
            # The frontend gates write buttons on these booleans so a
            # support_admin sees the facility list but no Save / Disable.
            "capabilities": {
                "facilities_write": role in ("super_admin", "platform_admin"),
                # FF-42-R001 H2: disable / re-enable, as their own gate decides them (IDENTITY_FEATURES=
                # platform_role_matrix), so the facility drawer offers neither when the server refuses it. The two
                # rows share their roles (test_platform_authority_h2 holds them equal). The users actions' answer
                # comes with the user detail instead (routes/admin_portal/users.py).
                "facilities_status_write": role in platform_authority.roles(
                    "POST /api/admin/portal/facilities/{barn_id}/disable", sorted(_FACILITY_WRITER_ROLES)),
            },
        }

    @router.get("/admin/portal/health")
    async def portal_health(user=Depends(get_current_user)):
        """Tiny liveness ping. Same gate as /me; no audit emission (called
        on every layout render — would flood the audit log). P01-E (D-08):
        carries the audit store's process-local health so the portal can show
        the audit-degraded indication and failure count. FF-42-R004: also when
        this privileged session ends (``session``), read from its row by the
        gate; the poll is not activity, so reading it never moves the time."""
        require_platform_role(user)
        return {"status": "ok", "platform_role": platform_role(user), "audit": audit.health(),
                "session": privileged_session.session_window(privileged_session.verdict_of(user))}

    # ------------------------------------------------------------------
    # Admin-2 — read-only dashboard endpoints
    # ------------------------------------------------------------------
    @router.get("/admin/portal/kpis")
    async def portal_kpis(request: Request, user=Depends(get_current_user)):
        """8 live KPIs + 7-day trend values for users / horses / facilities.

        30-second in-process cache. Audit-emit on every call so we have a
        trail of which platform admin looked at the dashboard when.
        """
        require_platform_role(user)
        now = time.monotonic()
        async with _KPI_LOCK:
            cache = _KPI_CACHE
            if cache["data"] is not None and (now - cache["ts"]) < _KPI_CACHE_TTL_S:
                data = cache["data"]
                cache_hit = True
            else:
                data = await _compute_kpis(db)
                cache_hit = False
                # A partial result is not cached: the next call re-reads, so a recovered
                # metric reappears at once and an outage is not shown for 30 s longer than it lasts.
                if not data.get("_partial"):
                    cache["ts"] = now
                    cache["data"] = data
        await audit.record(
            action="admin.portal.read.kpis",
            user=user, request=request,
            resource_type="admin_portal", resource_id="kpis",
            outcome="success", status_code=200,
            metadata={"cache_hit": cache_hit},
        )
        return data

    @router.get("/admin/portal/subscription-health")
    async def portal_subscription_health(request: Request, user=Depends(get_current_user)):
        """Single-card snapshot: status counts + webhook health.

        Reads ONLY from `subscriptions` + `billing_events`. Stripe IDs
        absent from the response (never join over Stripe). No cache —
        operators need fresh numbers when triaging an incident.
        """
        require_platform_role(user)

        # ADM-009 / P01-G (Codex N-417-01): a count that cannot be read is None, named and
        # counted in the meta keys; it is never shown as a zero.
        ms = MetricSet(logger, "admin.portal.subscription-health")

        async def _count(name, coll, query):
            v = await ms.get(name, coll.count_documents(query))
            return int(v) if v is not None else None

        # Subscription status counts.
        statuses = ("active", "trialing", "past_due", "canceled", "incomplete")
        status_counts = {}
        for s in statuses:
            status_counts[s] = await _count(f"status.{s}", db.subscriptions, {"status": s})

        # FD-2026-09-11-03: counts by the source that sold the subscription.
        # A Stripe row is one with a Stripe subscription id (legacy rows
        # predate `billing_provider`); store and manual rows carry theirs.
        provider_counts = {
            "stripe": await _count("provider.stripe", db.subscriptions, {"stripe_subscription_id": {"$ne": None}}),
        }
        for provider in ("apple", "google", "manual", "comped"):
            provider_counts[provider] = await _count(f"provider.{provider}", db.subscriptions,
                                                     {"billing_provider": provider})

        # Webhook health. `billing_events` rows end in one of the handler's own
        # statuses (routes/subscriptions_webhook_handlers.py); the two that mean
        # "Stripe was refused and will retry" are the unresolved ones. These
        # counts used to test `failed` and `processed`, which that ledger never
        # writes, so the first always read zero and the second counted every
        # event ever replayed three times (F-32-1).
        from routes.subscriptions_webhook_handlers import REPLAY_STATUSES
        unresolved = {"$in": sorted(REPLAY_STATUSES)}
        twenty_four_h = (datetime.now(timezone.utc) - timedelta(hours=24)).isoformat()
        failed_24h = await _count(
            "webhook.failed_last_24h", db.billing_events,
            {"processing_status": unresolved, "updated_at": {"$gte": twenty_four_h}},
        )
        stuck_in_retry = await _count(
            "webhook.stuck_in_retry", db.billing_events,
            {"retry_count": {"$gte": 3}, "processing_status": unresolved},
        )

        await audit.record(
            action="admin.portal.read.subscription_health",
            user=user, request=request,
            resource_type="admin_portal", resource_id="subscription_health",
            outcome="success", status_code=200,
        )
        return {
            "status_counts": status_counts,
            "provider_counts": provider_counts,
            "webhook_health": {
                "failed_last_24h": failed_24h,
                "stuck_in_retry": stuck_in_retry,
            },
            **ms.meta(),
        }

    @router.get("/admin/portal/activity")
    async def portal_activity(
        request: Request,
        limit: int = Query(default=25, ge=1, le=100),
        user=Depends(get_current_user),
    ):
        """Curated audit-log feed.

        Filters audit_log by an allowlist of action prefixes so the
        dashboard stays calm and operator-relevant (no marketplace
        signups / horse photo uploads / vet visit forms). Metadata is
        defensively scrubbed for sensitive-looking keys before
        returning.
        """
        require_platform_role(user)

        prefix_or = [
            {"action": {"$regex": f"^{p}", "$options": "i"}}
            for p in _ACTIVITY_PREFIXES
        ]
        # Codex round-1 (Admin-2) blocker fix: subtract dashboard-self
        # reads so the curated feed doesn't bury real admin events. The
        # reads left out are the ones that were served, by the same clause
        # as the recent lists on the detail pages: a refused or missing-id
        # Assist read (outcome denied / not_found) stays in the feed, and
        # `admin.portal.me` is one whole action, not a prefix.
        query = {"$and": [{"$or": prefix_or}, audit.not_a_served_read()]}

        items: List[Dict[str, Any]] = []
        try:
            cursor = db.audit_log.find(
                query,
                {
                    "_id": 0, "id": 1, "ts": 1, "actor_email": 1,
                    "actor_role": 1, "action": 1, "resource_type": 1,
                    "resource_id": 1, "outcome": 1, "status_code": 1,
                    "barn_id": 1, "metadata": 1,
                },
            ).sort("ts", -1).limit(limit)
            async for row in cursor:
                row["metadata"] = _scrub_metadata(row.get("metadata"))
                items.append(row)
        except Exception:
            logger.exception("admin.portal.activity feed query failed")
            items = []

        await audit.record(
            action="admin.portal.read.activity",
            user=user, request=request,
            resource_type="admin_portal", resource_id="activity",
            outcome="success", status_code=200,
            metadata={"limit": limit, "count": len(items)},
        )
        return {
            "items": items,
            "limit": limit,
            "allowlist_prefixes": list(_ACTIVITY_PREFIXES),
            "exclude_prefixes": list(_ACTIVITY_EXCLUDE_PREFIXES),
            "_generated_at": datetime.now(timezone.utc).isoformat(),
        }


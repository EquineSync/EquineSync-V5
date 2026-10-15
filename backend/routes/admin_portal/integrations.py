"""routes/admin_portal/integrations.py — Phase Admin-7A.2a per-surface
split of the Admin-7B Integrations endpoints.

Behaviour is byte-identical to the previous in-`portal.py` block.

Locked Admin-7B founder decisions (still binding):
  2. Integrations excludes `support_admin`.
  5. Static slugs only — `stripe`, `resend`, `webhooks`, `jobs` —
     never opaque Mongo refs.
  Stripe env contract: `STRIPE_API_KEY` first, `STRIPE_SECRET_KEY`
  fallback (Codex round-2 fix). See `core/billing_provisioning.py`
  for the Phase 15 source of truth.

Role + slug constants live at MODULE LEVEL so the source-level drift
guard test (`test_admin_portal_admin7a2.py`) can import them directly
and compare against the frontend section-caps mirror.
"""
from __future__ import annotations

import os
from typing import Any, Dict, List

from fastapi import Depends, HTTPException, Request

from core import audit
from core.permissions import platform_role, require_platform_role

from ._observations import UNAVAILABLE, MetricSet, health_label, observation

# The billing-event ledger is written by routes/subscriptions_webhook_handlers.py.
# A successfully handled event ends in STATUS_OK ("ok"), not "processed"; the two
# retryable outcomes are REPLAY_STATUSES (Codex R-417-01). The timestamp reported
# as the last valid observation is the handler's own `processed_at` (when it
# finished the event), not Stripe's `event_created_at`.
from routes.subscriptions_webhook_handlers import REPLAY_STATUSES, STATUS_OK


# ----------------------------------------------------------------------
# Module-level constants — promoted from build_router closure scope so
# drift-guard tests can `from .integrations import INTEGRATIONS_READ_ROLES`.
# ----------------------------------------------------------------------
INTEGRATIONS_READ_ROLES = {
    "super_admin", "platform_admin", "billing_admin", "read_only_auditor",
}
# Static integration slugs (decision 5 — never opaque Mongo refs).
INTEGRATION_SLUGS = ("stripe", "resend", "webhooks", "jobs")


def _require_integrations_read(u: Dict[str, Any]) -> None:
    if platform_role(u) not in INTEGRATIONS_READ_ROLES:
        raise HTTPException(403, "Your platform role cannot view integrations.")


def stripe_configured() -> bool:
    """Mirror the Phase 15 Stripe contract.

    Phase 15 (`routes/subscriptions.py`, `core/billing_provisioning.py`,
    `routes/membership.py`) all read **`STRIPE_API_KEY`**. The Admin
    Portal must therefore key its "configured" badge off the same
    var or it will report a false negative ("not configured") on a
    working production env. We also accept legacy `STRIPE_SECRET_KEY`
    as a non-authoritative fallback so a transient mis-named .env
    does not silently flip the badge.
    """
    return bool(
        (os.environ.get("STRIPE_API_KEY") or "").strip()
        or (os.environ.get("STRIPE_SECRET_KEY") or "").strip()
    )


def register(router, ctx) -> None:
    db = ctx.db
    get_current_user = ctx.get_current_user
    logger = ctx.logger

    INTEGRATION_LABELS = {
        "stripe": "Stripe (Payments)",
        "resend": "Resend (Transactional Email)",
        "webhooks": "Inbound Webhooks",
        "jobs": "Background Jobs",
    }

    async def _integration_status(slug: str) -> Dict[str, Any]:
        """Compute safe derived status for a static integration slug.
        Never returns secrets, raw env values, webhook URLs, or
        Stripe-shaped IDs.

        ADM-009 / P01-G: ``configured`` (a key or flag is present) is kept
        apart from ``observed`` (what the portal could actually read). The
        label is "healthy" only when the integration is configured, the
        observation query succeeded, something was in fact observed, and
        nothing needs attention. A failed query is "unavailable"; a
        configured integration with no observation is
        "configured_unobserved"; presence of a key never means healthy."""
        if slug == "stripe":
            configured = stripe_configured()
            ms = MetricSet(logger, "admin.portal.integration.stripe")

            async def _last_ok():
                row = await db.billing_events.find_one(
                    {"processing_status": STATUS_OK},
                    sort=[("processed_at", -1)],
                    projection={"_id": 0, "processed_at": 1, "event_created_at": 1},
                )
                return row if row else None

            async def _recent():
                # Recent sanitized summaries — count + status only.
                pipeline = [
                    {"$sort": {"event_created_at": -1}},
                    {"$limit": 50},
                    {"$group": {"_id": "$processing_status",
                                 "n": {"$sum": 1}}},
                ]
                out: List[Dict[str, Any]] = []
                async for r in db.billing_events.aggregate(pipeline):
                    out.append({
                        "processing_status": str(r.get("_id") or "unknown"),
                        "count": int(r.get("n") or 0),
                    })
                return out

            last_row = await ms.get("last_successful_event_at", _last_ok())
            stale_count = await ms.get("stale_count", db.billing_events.count_documents({
                "processing_status": {"$in": sorted(REPLAY_STATUSES)},
            }))
            recent_summaries = await ms.get("recent_summaries", _recent())
            observed_ok = not ms.partial
            last_processed = (last_row or {}).get("processed_at")
            return {
                "slug": "stripe",
                "label": INTEGRATION_LABELS["stripe"],
                "configured": configured,
                "observed": observation(ok=observed_ok, last_valid_observation_at=last_processed,
                                        basis="processed_at of the latest billing event the webhook handler "
                                              "finished with status ok; retryable statuses counted",
                                        unavailable=ms.unavailable),
                "status_label": health_label(configured=configured, observed_ok=observed_ok,
                                             has_observation=last_row is not None,
                                             attention=bool(stale_count)),
                "last_successful_event_at": (last_row or {}).get("event_created_at"),
                "last_processed_at": last_processed,
                "stale_count": int(stale_count) if stale_count is not None else None,
                "retry_count": int(stale_count) if stale_count is not None else None,
                "recent_summaries": recent_summaries,
            }

        if slug == "resend":
            configured = bool(os.environ.get("RESEND_API_KEY"))
            ms = MetricSet(logger, "admin.portal.integration.resend")
            pending_count = await ms.get("pending_email_count", db.subscriptions.count_documents(
                {"pending_emails": {"$exists": True, "$ne": []}}
            ))
            observed_ok = not ms.partial
            # The portal holds no record of a delivered message, so a key alone is
            # "configured, unobserved", never healthy.
            return {
                "slug": "resend",
                "label": INTEGRATION_LABELS["resend"],
                "configured": configured,
                "observed": observation(ok=observed_ok, last_valid_observation_at=None,
                                        basis="no delivery record is kept here; pending queue only",
                                        unavailable=ms.unavailable),
                "status_label": health_label(configured=configured, observed_ok=observed_ok,
                                             has_observation=False, attention=False),
                "pending_email_count": int(pending_count) if pending_count is not None else None,
            }

        if slug == "webhooks":
            # Configured means the inbound signing secret is present, not a constant.
            configured = bool((os.environ.get("STRIPE_WEBHOOK_SECRET") or "").strip())
            ms = MetricSet(logger, "admin.portal.integration.webhooks")

            async def _last_ok():
                row = await db.billing_events.find_one(
                    {"processing_status": STATUS_OK},
                    sort=[("processed_at", -1)],
                    projection={"_id": 0, "processed_at": 1, "event_created_at": 1},
                )
                return row if row else None

            stale_count = await ms.get("stale_count", db.billing_events.count_documents({
                "processing_status": {"$in": sorted(REPLAY_STATUSES)},
            }))
            last_row = await ms.get("last_successful_event_at", _last_ok())
            observed_ok = not ms.partial
            last_processed = (last_row or {}).get("processed_at")
            return {
                "slug": "webhooks",
                "label": INTEGRATION_LABELS["webhooks"],
                "configured": configured,
                "observed": observation(ok=observed_ok, last_valid_observation_at=last_processed,
                                        basis="processed_at of the latest inbound event the webhook handler "
                                              "finished with status ok; retryable statuses counted",
                                        unavailable=ms.unavailable),
                "status_label": health_label(configured=configured, observed_ok=observed_ok,
                                             has_observation=last_row is not None,
                                             attention=bool(stale_count)),
                "stale_count": int(stale_count) if stale_count is not None else None,
                "last_successful_event_at": (last_row or {}).get("event_created_at"),
                "last_processed_at": last_processed,
            }

        if slug == "jobs":
            scheduler_enabled = (
                os.environ.get("SCHEDULER_ENABLED") or "true"
            ).strip().lower() in ("1", "true", "yes", "on")
            # No job leaves a heartbeat the portal can read, so an enabled scheduler is
            # "configured, unobserved" until one does (later packet), never healthy. The flag
            # is also not what the loops consult: core/lifespan.py starts each loop unless its
            # own DISABLE_* variable is set, so "configured" here is a stated intent, not
            # effective configuration (Codex N-417-01).
            return {
                "slug": "jobs",
                "label": INTEGRATION_LABELS["jobs"],
                "configured": scheduler_enabled,
                "observed": observation(ok=True, last_valid_observation_at=None,
                                        basis="no job heartbeat is recorded; SCHEDULER_ENABLED is a stated "
                                              "intent, the loops consult their own DISABLE_* flags"),
                "status_label": health_label(configured=scheduler_enabled, observed_ok=True,
                                             has_observation=False, attention=False,
                                             not_configured_label="disabled"),
                "scheduler_enabled": scheduler_enabled,
            }

        raise HTTPException(404, "Unknown integration slug.")

    @router.get("/admin/portal/integrations")
    async def list_integrations(request: Request,
                                user=Depends(get_current_user)):
        require_platform_role(user)
        _require_integrations_read(user)
        items = []
        for slug in INTEGRATION_SLUGS:
            try:
                items.append(await _integration_status(slug))
            except Exception:
                # The row is shown as unavailable rather than dropped (ADM-009).
                logger.exception("admin.portal.integrations summary failed for %s", slug)
                items.append({
                    "slug": slug,
                    "label": INTEGRATION_LABELS.get(slug, slug),
                    "configured": None,
                    "observed": observation(ok=False, last_valid_observation_at=None,
                                            basis="status computation failed", unavailable=["status"]),
                    "status_label": UNAVAILABLE,
                })
        await audit.record(
            action="admin.portal.read.integrations",
            user=user, request=request,
            resource_type="admin_portal", resource_id="integrations",
            outcome="success", status_code=200,
            metadata={"count": len(items)},
        )
        return {"items": items, "total": len(items)}

    @router.get("/admin/portal/integrations/{slug}")
    async def get_integration_detail(slug: str, request: Request,
                                     user=Depends(get_current_user)):
        require_platform_role(user)
        _require_integrations_read(user)
        s = (slug or "").strip().lower()
        if s not in INTEGRATION_SLUGS:
            raise HTTPException(404, "Unknown integration slug.")
        detail = await _integration_status(s)
        await audit.record(
            action="admin.portal.read.integration_detail",
            user=user, request=request,
            resource_type="admin_portal", resource_id=f"integration:{s}",
            outcome="success", status_code=200,
            metadata={"slug": s},
        )
        return detail

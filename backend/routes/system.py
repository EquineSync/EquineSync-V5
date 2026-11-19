"""routes/system.py — System probes (root + readiness health).

Extracted from server.py (Phase 3B). No API behavior change except an
**additive** ``dependencies`` block on ``/api/health`` (booleans only — never
exposes secret values, URLs, tokens, or keys).
"""
from __future__ import annotations

import logging
import os
import re
from typing import Any, Dict

from fastapi import APIRouter
from fastapi.responses import JSONResponse

from core.config import (
    is_production,
    enforce_email_verification,
    rate_limit_enabled,
    auto_seed_enabled,
    allow_seed_route,
)
from core.monitoring import sentry_configured
from core import db_watchdog, runtime_state

logger = logging.getLogger(__name__)

SERVICE_NAME = "equinesync-api"


def dependencies_snapshot(env=None) -> dict:
    """Booleans-only posture of cross-cutting subsystems for /api/health.

    Pure + env-injectable for testing. Never exposes secret values, URLs, or
    keys — only derived booleans. ``seed_route_enabled`` reports **effective**
    route availability (production is always off, regardless of the flag),
    mirroring the actual seed-route access policy without changing it.
    """
    e = os.environ if env is None else env
    return {
        "mailer_configured": bool((e.get("RESEND_API_KEY") or "").strip()),
        "email_verification_enforced": enforce_email_verification(e),
        "rate_limiting_enabled": rate_limit_enabled(e),
        "auto_seed_enabled": auto_seed_enabled(e),
        "seed_route_enabled": (not is_production(e)) and allow_seed_route(e),
        "sentry_configured": sentry_configured(e),
    }


def build_router(db) -> APIRouter:
    router = APIRouter(tags=["system"])

    async def _build_health():
        """Shared readiness body + status (Mongo ping + booleans-only posture).

        Returns a freshly-built dict each call so callers can safely extend
        their own copy without mutating anyone else's response.
        """
        db_ok = False
        try:
            await db.command("ping")
            db_ok = True
        except Exception:
            logger.exception("health: database ping failed")

        body = {
            "status": "ok" if db_ok else "degraded",
            "service": SERVICE_NAME,
            "version": os.environ.get("APP_VERSION", "0.1.0"),
            "database": "connected" if db_ok else "unreachable",
            "config": {
                "jwt_configured": bool(os.environ.get("JWT_SECRET", "").strip()),
                "cors_configured": bool(os.environ.get("CORS_ORIGINS", "").strip()),
                "environment": "production" if is_production() else "development",
            },
            # Additive (Phase 3B): booleans only — no secrets/URLs/keys/values.
            "dependencies": dependencies_snapshot(),
        }
        return body, (200 if db_ok else 503)

    @router.get("/")
    async def root():
        return {"app": "EquineSync", "status": "ok"}

    @router.get("/health")
    async def health():
        """Legacy readiness probe (Phase 3B) — kept byte-compatible.

        Reports config validity + DB connectivity. Never exposes secret values.
        """
        body, status = await _build_health()
        return JSONResponse(body, status_code=status)

    @router.get("/health/live")
    async def health_live():
        """Liveness probe (Phase 10B). Process-up only — NEVER touches Mongo or
        any external service, so a transient DB blip can't trigger a restart
        of an otherwise-healthy process.

        FF-44-R006: when ENABLE_LIVENESS_DB_WATCHDOG is on, it returns 503
        once core.db_watchdog has seen the database unreachable continuously
        for LIVENESS_DB_STUCK_SECONDS, so the platform restarts a process
        whose connection is stuck (28 Oct 2026). It reads the watchdog's
        memory only; the watchdog does the pinging in the background."""
        if db_watchdog.stuck():
            return JSONResponse({"status": "stuck", "service": SERVICE_NAME,
                                 "reason": "database unreachable"}, status_code=503)
        return {"status": "alive", "service": SERVICE_NAME}

    _stripe_account_cache: Dict[str, Any] = {}

    async def _stripe_account_snapshot() -> Dict[str, Any]:
        """Which Stripe account the configured key belongs to (id and mode only,
        never the key). Directive 26 F-26-4 (28 Sep 2026): staging's key and its
        webhook destinations were in different sandboxes, and a prefix check
        proves mode, never account. Looked up once per process, on the first
        readiness call, with a short timeout; failures report as unavailable."""
        if _stripe_account_cache:
            return dict(_stripe_account_cache)
        key = (os.environ.get("STRIPE_API_KEY") or "").strip()
        if not key:
            snap = {"configured": False}
        else:
            snap = {"configured": True, "mode": "live" if key.startswith(("sk_live_", "rk_live_")) else "test"}
            try:
                import asyncio
                import stripe as _stripe

                def _lookup():
                    return _stripe.StripeClient(key).v1.accounts.retrieve_current()

                acct = await asyncio.wait_for(asyncio.to_thread(_lookup), timeout=6)
                acct_obj = acct if isinstance(acct, dict) else acct.to_dict()
                snap["account_id"] = acct_obj.get("id")
            except Exception as ex:  # network, permission, timeout: report, never fail readiness
                snap["account_id"] = None
                snap["error_class"] = type(ex).__name__
        _stripe_account_cache.update(snap)
        return dict(snap)

    def _release_snapshot() -> Dict[str, Any]:
        """Which code this process runs (FF-44-R001): the commit the platform
        deployed. Render sets RENDER_GIT_COMMIT on every deploy, so it comes
        first here on purpose (core.monitoring prefers SENTRY_RELEASE for the
        Sentry release name); SENTRY_RELEASE is only the fallback. Only a full
        40-character commit hash is echoed; anything else is reported as
        unrecognised, never shown, and does not fall through to the fallback."""
        for source in ("RENDER_GIT_COMMIT", "SENTRY_RELEASE"):
            raw = (os.environ.get(source) or "").strip().lower()
            if raw:
                if re.fullmatch(r"[0-9a-f]{40}", raw):
                    return {"commit": raw, "source": source}
                return {"commit": None, "source": source, "unrecognised": True}
        return {"commit": None, "source": None}

    @router.get("/health/ready")
    async def health_ready():
        """Readiness probe (Phase 10B). Same dependency check as /health, plus
        additive, no-secret runtime fields. A defensive copy is made so /health
        can never inherit these by mutation.

        Unlike /health, this probe also degrades to 503 when any startup
        index/integrity block recorded a failure (see core/runtime_state.py).
        The deploy workflow's health gate checks only the status code, so
        this is what makes a real index-creation failure fail a deploy.
        A block that simply hasn't run yet does not degrade readiness."""
        body, status = await _build_health()
        ready_body = dict(body)  # copy before extending — /health stays clean
        ready_body.update(runtime_state.snapshot())
        ready_body["stripe_account"] = await _stripe_account_snapshot()
        ready_body["release"] = _release_snapshot()
        # Who must pay before access now, and any role name in PAYWALL_GATE_ROLES that was not recognised: a
        # mistyped name covers nobody, so the setting is read back here after a build (core/paywall_gate.py).
        from core import paywall_gate
        ready_body["payment_before_access"] = paywall_gate.snapshot()
        if ready_body["index_blocks_failed"]:
            ready_body["status"] = "degraded"
            status = 503
        return JSONResponse(ready_body, status_code=status)

    return router

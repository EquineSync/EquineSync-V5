"""routes/admin.py — Admin / system maintenance routes.

Extracted from server.py (Phase 3B). Houses the destructive, 2E-hardened
seed route and the admin tenant-reset. Co-locating the seed authorization
logic here keeps the destructive surface auditable in one place.

Seed protections preserved verbatim (Security Patch 2E):
  - Always blocked in production (404), even with ALLOW_SEED_ROUTE=true.
  - Outside production: disabled by default (404); when enabled requires an
    authenticated admin + explicit {"confirm": "SEED"} body.
"""
from __future__ import annotations

from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from pydantic import BaseModel

from core.config import is_production, allow_seed_route, evaluate_seed_access
from core.permissions import require, require_capability, require_platform_role
from core.tenancy import resolve_barn_id
from core import admin_action_claims as claims
from core import audit
from core import privileged_session
from core.audit_route import AuditedRoute, remember_user

_security = HTTPBearer(auto_error=False)


class SeedBody(BaseModel):
    confirm: Optional[str] = None


class TenantResetBody(BaseModel):
    scope: str = "onboarding"  # 'onboarding' | 'all_setup_data'
    confirm: str  # must equal "RESET"


def build_router(*, db, get_current_user, track, run_seed) -> APIRouter:
    """Factory.

    - ``get_current_user``: server's JWT dependency callable (also called
      directly with explicit creds inside the seed route).
    - ``track``: internal analytics recorder (``_track``) used by tenant-reset.
    - ``run_seed``: ``seed_data.run_seed`` coroutine (db-bound at call time).
      The launch-safe seeder clears workspace records and creates only a blank
      starter barn shell; it does not create users, horses, invoices, or care data.
    """
    # P01-E (D-08, F-06-4): 403s leave an awaited permission.denied row.
    # The seed route resolves its optional credentials by hand (a missing or
    # bad token must not 401 there), so it keeps the bare dependency; the
    # remembering wrapper below takes a Request first and is for Depends().
    _resolve_user = get_current_user
    get_current_user = remember_user(get_current_user)
    router = APIRouter(tags=["admin"], route_class=AuditedRoute)

    @router.post("/seed")
    async def seed_route(
        body: Optional[SeedBody] = None,
        request: Request = None,
        creds: Optional[HTTPAuthorizationCredentials] = Depends(_security),
    ):
        """Destructive reset to a launch-safe starter workspace."""
        role = None
        user = None
        if creds is not None:
            try:
                user = await _resolve_user(creds, request)
                role = user.get("role")
            except HTTPException:
                role = None  # invalid/expired token → treat as non-admin
        confirm_ok = bool(body and body.confirm == "SEED")
        allowed, code, detail = evaluate_seed_access(
            is_prod=is_production(),
            allow_route=allow_seed_route(),
            authenticated=creds is not None,
            role=role,
            confirm_ok=confirm_ok,
        )
        headers = None
        if allowed and user is not None and privileged_session.holds_platform_role(user):
            # P01-D (D-03 (4)): destructive maintenance needs the privileged
            # session and a fresh step-up; the refusal is audited as denied below.
            try:
                privileged_session.enforce_step_up(user)
            except HTTPException as exc:
                allowed, code, detail, headers = False, exc.status_code, exc.detail, exc.headers
        await audit.record(
            action="admin.seed.attempt", request=request, user=user, actor_role=role,
            resource_type="system", resource_id="seed",
            outcome=("success" if allowed else "denied"),
            status_code=(200 if allowed else code),
            metadata={"is_production": is_production(), "role": role,
                      "confirm_ok": confirm_ok, "code": code},
        )
        if not allowed:
            raise HTTPException(status_code=code, detail=detail, headers=headers)
        # P01-E2 (D-08a): destructive maintenance, fail-closed: the intent row is
        # acknowledged before the reset runs; the linked outcome follows it.
        # R-487-02: the reset never clears the audit trail (core.seed_data keeps
        # audit_log out of its collections), so the attempt row above, this intent
        # and the outcome all survive it. R-487-D06: the reset is bounded to the
        # records that existed when it started (core.seed_data captures the
        # generation first), so a late delete never removes data created after
        # it; an uncertain reset is held, never re-run automatically.
        async def prepare() -> Dict[str, Any]:
            return {"intent": {"is_production": is_production()}}

        async def effect(attempt) -> Optional[bool]:
            result = await run_seed(db)
            attempt.evidence["result"] = {k: v for k, v in (result or {}).items()
                                          if isinstance(v, (bool, int, str))} if isinstance(result, dict) else {}
            return True

        async def receipt(attempt) -> Dict[str, Any]:
            return dict(attempt.evidence.get("result") or {"ok": True})

        return await claims.run(
            db, request=request, user=user, action="admin.seed", resource_type="system", resource_id="seed",
            payload={"confirm": body.confirm if body else None},
            prepare=prepare, effect=effect, complete=receipt, receipt=receipt, landed=None)

    @router.post("/admin/tenant-reset")
    async def tenant_reset(body: TenantResetBody, request: Request,
                            user=Depends(get_current_user)):
        # Audit X1 (2 Oct 2026): this deletes setup data with no barn filter, for
        # every barn at once, and was open to any barn's admin. It is a
        # single-tenant development tool: platform super_admin only, and never
        # in production.
        require_platform_role(user, "super_admin")
        privileged_session.enforce_step_up(user)  # P01-D (D-03 (4)): sensitive action, step-up
        if is_production():
            raise HTTPException(403, "Tenant reset is disabled in production")
        if body.confirm != "RESET":
            raise HTTPException(400, "Confirmation token required (send confirm=\"RESET\")")
        if body.scope not in ("onboarding", "all_setup_data"):
            raise HTTPException(400, "Unknown scope")
        cleared: Dict[str, int] = {}
        # P01-E (D-08): critical. The intent row must be acknowledged before any
        # delete; the admin.tenant_reset row is the linked outcome.
        async with audit.required_action(
            action="admin.tenant_reset", request=request, user=user,
            resource_type="barn", resource_id=resolve_barn_id(user), metadata={"scope": body.scope},
        ) as act:
            act.external_started()
            if body.scope == "onboarding":
                r = await db.onboarding_progress.delete_many({})
                cleared["onboarding_progress"] = r.deleted_count
            else:
                for c in ["onboarding_progress", "barn", "locations", "feed_templates",
                          "inventory", "recurring_schedules", "staff_invites", "invites"]:
                    r = await db[c].delete_many({})
                    cleared[c] = r.deleted_count
            await track("tenant.reset", {"scope": body.scope, "cleared": cleared}, user["id"])
            act.note(scope=body.scope, cleared=cleared)
        return {"ok": True, "cleared": cleared, **act.summary()}

    return router

"""routes/retention.py — platform-admin surface for the retention job and
legal holds (core/retention.py, FD-2026-09-09-20).

Platform-tier authority, the same bar routes/admin_billing_actions.py sets:
this is EquineSync operating its own retention policy, not a barn-scoped
capability.

    GET  /admin/retention/policy               any platform role
    GET  /admin/retention/runs                 any platform role
    POST /admin/retention/run  {apply: false}  any platform role (dry run)
    POST /admin/retention/run  {apply: true}   super_admin, platform_admin
    GET  /admin/retention/legal-holds          any platform role
    POST /admin/retention/legal-holds          super_admin, platform_admin, support_admin
    POST /admin/retention/legal-holds/{id}/lift  super_admin only

The register's SLA table says a legal hold is "lifted only by the founder";
``super_admin`` is the founder's platform role, so lifting is that role
alone. A manual apply run is an explicit admin action and does not depend on
``RETENTION_JOB_APPLY``; that flag governs only the background loop.
"""
from __future__ import annotations

from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from core import retention
from core.permissions import require_platform_role

_APPLY_ROLES = ("super_admin", "platform_admin")
_HOLD_PLACE_ROLES = ("super_admin", "platform_admin", "support_admin")
_HOLD_LIFT_ROLES = ("super_admin",)


class RunIn(BaseModel):
    apply: bool = False
    limit: Optional[int] = Field(default=None, ge=1, le=5000)


class RecoveryRunIn(RunIn):
    after: Optional[str] = Field(default=None, min_length=1, max_length=120, pattern=r"^[a-zA-Z0-9_-]+$")


class HoldScopeIn(BaseModel):
    collection: Optional[str] = Field(default=None, max_length=120)
    record_id: Optional[str] = Field(default=None, max_length=120)
    user_id: Optional[str] = Field(default=None, max_length=120)
    barn_id: Optional[str] = Field(default=None, max_length=120)


class HoldIn(BaseModel):
    reference: str = Field(min_length=3, max_length=200)
    reason: str = Field(min_length=3, max_length=2000)
    scope: HoldScopeIn


class LiftIn(BaseModel):
    note: Optional[str] = Field(default=None, max_length=2000)


def build_router(*, db, get_current_user) -> APIRouter:
    router = APIRouter(prefix="/admin/retention", tags=["admin-retention"])

    @router.get("/policy")
    async def get_policy(user=Depends(get_current_user)) -> Dict[str, Any]:
        require_platform_role(user)
        return retention.policy()

    @router.get("/runs")
    async def list_runs(user=Depends(get_current_user)):
        require_platform_role(user)
        return {"runs": await retention.recent_runs(db)}

    @router.post("/run")
    async def run_now(body: RunIn, user=Depends(get_current_user)):
        if body.apply:
            require_platform_role(user, *_APPLY_ROLES)
        else:
            require_platform_role(user)
        return await retention.run_retention_job(
            db, apply=body.apply, trigger="admin", actor=user, limit=body.limit,
        )

    @router.get("/recovery/inventory")
    async def recovery_inventory(limit: int = 500, after: Optional[str] = Query(default=None, min_length=1, max_length=120, pattern=r"^[a-zA-Z0-9_-]+$"), user=Depends(get_current_user)):
        require_platform_role(user, "super_admin")
        if not 1 <= limit <= 5000:
            raise HTTPException(422, "limit must be between 1 and 5000")
        from core.recovery_disposition import inventory
        return await inventory(db, limit=limit, after=after)

    @router.post("/recovery/rewrap")
    async def recovery_rewrap(body: RecoveryRunIn, user=Depends(get_current_user)):
        require_platform_role(user, "super_admin")
        from core.recovery_disposition import rewrap_batch
        return await rewrap_batch(db, apply=body.apply, limit=body.limit or 500, after=body.after)

    @router.get("/legal-holds")
    async def list_holds(status: Optional[str] = None, user=Depends(get_current_user)):
        require_platform_role(user)
        if status not in (None, retention.HOLD_ACTIVE, retention.HOLD_LIFTED):
            raise HTTPException(400, "status must be active or lifted")
        return {"holds": await retention.list_legal_holds(db, status=status)}

    @router.post("/legal-holds", status_code=201)
    async def place_hold(body: HoldIn, user=Depends(get_current_user)):
        require_platform_role(user, *_HOLD_PLACE_ROLES)
        try:
            return await retention.place_legal_hold(
                db, reference=body.reference, reason=body.reason,
                scope=body.scope.model_dump(), placed_by=user,
            )
        except retention.LegalHoldError as exc:
            raise HTTPException(400, str(exc))

    @router.post("/legal-holds/{hold_id}/lift")
    async def lift_hold(hold_id: str, body: LiftIn, user=Depends(get_current_user)):
        require_platform_role(user, *_HOLD_LIFT_ROLES)
        try:
            return await retention.lift_legal_hold(db, hold_id, lifted_by=user, note=body.note)
        except retention.LegalHoldError as exc:
            status = 404 if "not found" in str(exc).lower() else 409
            raise HTTPException(status, str(exc))

    return router

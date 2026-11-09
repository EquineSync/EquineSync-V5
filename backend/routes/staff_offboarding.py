"""Offboarding preview and apply (FF-22-R008). See core/staff_offboarding.py and core/staff_offboarding_apply.py.

Every route except ``capabilities`` answers 404 unless ``FACILITY_FEATURES``
names ``offboarding``. The preview is read-only; apply also needs
``IDENTITY_FEATURES=barn_staff_end``.
"""
from __future__ import annotations

from typing import Any, Dict

from fastapi import APIRouter, Body, Depends, HTTPException, Request

from core import audit, barn_scope, barn_staff_end
from core import staff_offboarding_apply as offboarding_apply
from core import staff_offboarding as so
from core.permissions import require_capability
from core.tenancy import resolve_barn_id


def build_router(*, db, get_current_user) -> APIRouter:
    router = APIRouter(tags=["staff-offboarding"])
    root = "/staff-offboarding"

    def _require_on() -> None:
        if not so.enabled():
            raise HTTPException(404, "Not found")

    @router.get(f"{root}/capabilities")
    async def capabilities(user=Depends(get_current_user)):
        on = so.enabled()
        return {"enabled": on, "can_preview": on and barn_scope.is_barn_management(user),
                "can_apply": on and barn_scope.is_barn_management(user) and barn_staff_end.enabled(),
                "not_built": {"effective_time": "Applying at a later effective time"} if on else {}}

    @router.get(f"{root}/people", dependencies=[Depends(require_capability("staff:read", get_current_user))])
    async def people(user=Depends(get_current_user)):
        _require_on()
        barn_id = resolve_barn_id(user)
        return {"people": await so.people(db, user, barn_id), "unfinished": await offboarding_apply.unfinished(db, user, barn_id)}

    @router.post(f"{root}/preview", dependencies=[Depends(require_capability("staff:read", get_current_user))])
    async def preview(request: Request, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        """Read-only: what this staff member holds, gave, and is named on, and who could take it over."""
        _require_on()
        barn_id = resolve_barn_id(user)
        result = await so.preview(db, user, barn_id, body.get("staff_user_id"))
        await audit.record(action="staff_offboarding.previewed", user=user, request=request,
                           resource_type="user", resource_id=result["person"]["id"], outcome="success",
                           status_code=200, metadata={"barn_id": barn_id, **result["counts"]}, _db=db)
        return result

    @router.post(f"{root}/apply", dependencies=[Depends(require_capability("staff:read", get_current_user))])
    async def apply(request: Request, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        """Move the person's work to a replacement, then end their staff membership here (audited inside)."""
        _require_on()
        return await offboarding_apply.apply(db, user, resolve_barn_id(user), body, request=request)

    @router.post(f"{root}/finish", dependencies=[Depends(require_capability("staff:read", get_current_user))])
    async def finish(request: Request, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        """Finish a run whose access ended with trainer connections still open (audited inside)."""
        _require_on()
        return await offboarding_apply.finish(db, user, resolve_barn_id(user), body, request=request)

    return router

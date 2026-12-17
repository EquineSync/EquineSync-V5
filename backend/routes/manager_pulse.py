"""FF-29-R005 PR 1 (#1701 item 12): GET /manager-pulse, behind COMMS_FEATURES=manager_pulse (core/manager_pulse.py).

Barn management only (admin, barn owner, barn manager). With the switch off it is not found, like the other switched
Comms routes; the Today card shows nothing then.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import JSONResponse

from core import manager_pulse


def build_router(db, get_current_user) -> APIRouter:
    router = APIRouter()

    @router.get("/manager-pulse")
    async def read_manager_pulse(user=Depends(get_current_user)):
        if not manager_pulse.enabled():
            raise HTTPException(404, "Not found")
        # A platform account with no barn of its own, and none chosen, has no barn's pulse: get_current_user reads it as
        # being in the legacy "primary" barn (core/tenancy.resolve_barn_id), which may not be its barn. This only
        # refuses: pd18 in test_privileged_session_p01d pins this statement's code, so a change to it fails there.
        from core.permissions import PLATFORM_ROLES, platform_role
        if platform_role(user) in PLATFORM_ROLES and user.get("barn_id") == user.get("home_barn_id"):
            row = await db.users.find_one({"id": user.get("id")}, {"_id": 0, "barn_id": 1})
            if not str((row or {}).get("barn_id") or "").strip():
                raise HTTPException(404, "Not found")
        from core import barn_scope
        if not barn_scope.is_barn_management(user):
            raise HTTPException(403, "The manager pulse is for barn management.")
        return JSONResponse(await manager_pulse.build(db, user), headers={"Cache-Control": "no-store, private"})

    return router

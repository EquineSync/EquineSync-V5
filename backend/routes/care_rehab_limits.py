"""Stall-rest restrictions as versions, and the review items an over-limit rehab step raises (FF-10-R007, slice 2).
See core/care_rehab_limits.py.

Mounted only when ``CARE_REHAB_LIMITS_ENABLED`` is true for the environment. Whoever manages stall rest revises an
order's restrictions; barn management or a trainer lists and resolves the review items. Both are audited.
"""
from __future__ import annotations

from fastapi import APIRouter, Body, Depends, HTTPException, Request

from core import audit
from core import care_rehab_limits as limits
from core import delegation
from core.horse_scope import fenced_horse_ids, horse_read_filter
from core.permissions import require_capability
from core.tenancy import resolve_barn_id


def build_router(*, db, get_current_user) -> APIRouter:
    router = APIRouter(tags=["care-rehab-limits"])

    @router.patch(
        "/horses/{horse_id}/stall-rest/restrictions",
        dependencies=[Depends(require_capability("stall_rest:manage", get_current_user))],
    )
    async def revise(horse_id: str, request: Request, body: dict = Body(...), user=Depends(get_current_user)):
        horse = await db.horses.find_one(horse_read_filter(user, {"id": horse_id}), {"_id": 0})
        if not horse or horse_id in await fenced_horse_ids(db, user):
            raise HTTPException(404, "Horse not found")
        await delegation.require_for_horse(db, user, "stall_rest:manage", horse)  # #1780: the delegator's reach too
        result = await limits.revise_restrictions(db, horse, user, body or {})
        order = result["order"]
        await audit.record(action="stall_rest.restrictions_revised", user=user, request=request, resource_type="horse",
                           resource_id=horse_id, outcome="success", status_code=200,
                           metadata={"order_id": order["id"], "version": order["restrictions_version"],
                                     "turnout": order["restrictions"]["turnout"]}, _db=db)
        return result

    @router.get("/care/rehab-flags")
    async def flags(horse_id: str | None = None, include_resolved: bool = False, user=Depends(get_current_user)):
        return await limits.list_flags(db, user, resolve_barn_id(user), horse_id=horse_id,
                                       include_resolved=include_resolved)

    @router.post("/care/rehab-flags/{flag_id}/resolve")
    async def resolve(flag_id: str, request: Request, body: dict = Body(...), user=Depends(get_current_user)):
        barn_id = resolve_barn_id(user)
        done = await limits.resolve_flag(db, user, barn_id, flag_id, body or {})
        await audit.record(action="care.rehab_flag.resolved", user=user, barn_id=barn_id, request=request,
                           resource_type="care_rehab_flag", resource_id=flag_id, outcome="success", status_code=200,
                           metadata={"task_id": done.get("task_id"), "reasons": done.get("reasons")}, _db=db)
        return done

    return router

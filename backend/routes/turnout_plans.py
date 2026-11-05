"""Turnout plan designees (FF-18-R004). See core/turnout_plans.py.

404 unless ``FACILITY_FEATURES`` names ``turnout_plans``.
"""
from __future__ import annotations

from typing import Any, Dict

from fastapi import APIRouter, Body, Depends, HTTPException, Request

from core import audit
from core import turnout_plans as tp
from core.tenancy import resolve_barn_id


def build_router(*, db, get_current_user) -> APIRouter:
    router = APIRouter(tags=["turnout-plans"])
    root = "/turnout-plans/designees"

    def _require_on() -> None:
        if not tp.enabled():
            raise HTTPException(404, "Not found")

    @router.get(f"{root}/capabilities")
    async def capabilities(user=Depends(get_current_user)):
        return tp.designee_capabilities(user)

    @router.get(root)
    async def list_designees(user=Depends(get_current_user)):
        _require_on()
        return await tp.list_designees(db, user, resolve_barn_id(user))

    @router.get(f"{root}/people")
    async def designee_people(user=Depends(get_current_user)):
        _require_on()
        return await tp.designee_people(db, user, resolve_barn_id(user))

    @router.post(root)
    async def designate(request: Request, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        _require_on()
        row = await tp.designate(db, user, resolve_barn_id(user), body.get("user_id"), revoke=body.get("revoke") is True,
                                 designated_by=body.get("designated_by"))
        # One row per designation ended, naming its designator, as offboarding records them.
        for designator in row.get("ended_for") or [row["designated_by"]]:
            await audit.record(action="turnout_plans.designee_revoked" if body.get("revoke") is True else "turnout_plans.designated",
                               user=user, request=request, resource_type="turnout_plan_designee", resource_id=row["user_id"],
                               outcome="success", status_code=200, metadata={"designated_by": designator}, _db=db)
        return row

    return router

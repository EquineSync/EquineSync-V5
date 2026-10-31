"""The rider assessment rubric and each barn's rubric settings (FF-16-R008). See core/rider_rubric.py.

Every route answers 404 unless ``TRAINING_FEATURES`` names ``assessments``.
"""
from __future__ import annotations

from typing import Any, Dict

from fastapi import APIRouter, Body, Depends, Request

from core import audit
from core import rider_rubric as rr


def build_router(*, db, get_current_user) -> APIRouter:
    router = APIRouter(tags=["rider rubric"])

    @router.get("/rider-rubric")
    async def read(user=Depends(get_current_user)):
        rr.require_enabled()
        return await rr.read(db, user)

    @router.get("/rider-rubric/settings")
    async def read_settings(user=Depends(get_current_user)):
        rr.require_enabled()
        return await rr.read_settings(db, user)

    @router.put("/rider-rubric/settings")
    async def update_settings(request: Request, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        rr.require_enabled()
        view = await rr.update_settings(db, user, body)
        await audit.record(action="rider_rubric.settings_changed", user=user, request=request, resource_type="rider_rubric_settings",
                           resource_id=view["barn_id"], outcome="success", status_code=200,
                           metadata={"version": view["version"], "disciplines_off": view["disciplines_off"]}, _db=db)
        return view

    return router

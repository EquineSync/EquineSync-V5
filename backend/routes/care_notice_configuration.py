"""Care reminder, help and escalation configuration (FF-21-R007).

Read-only. Management and trainers see every trigger, its recipients and
channels, whether it is on for the barn and what controls it, and any
missing configuration. See core/care_notice_configuration.py.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Response

from core import barn_scope
from core import care_notice_configuration as notices
from core.tenancy import resolve_barn_id


def build_router(*, db, get_current_user) -> APIRouter:
    router = APIRouter(tags=["care-notice-configuration"])

    @router.get("/care/notice-configuration")
    async def read_notice_configuration(response: Response, user=Depends(get_current_user)):
        barn_scope.require_barn_lead(user, "Barn management or a trainer reviews care notices")
        response.headers["Cache-Control"] = "no-store"
        return await notices.configuration(db, barn_id=resolve_barn_id(user))

    return router

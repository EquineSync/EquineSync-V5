"""Observational Wellness Pulse (FF-11-R006). See core/care_wellness_pulse.py.

Mounted only when ``CARE_WELLNESS_PULSE_ENABLED`` is true for the
environment. A read: barn management, the horse's assigned trainer, and the
people the owner timeline admits to its owner view.
"""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse

from core import care_wellness_pulse as pulse_
from core.tenancy import resolve_barn_id


def build_router(*, db, get_current_user) -> APIRouter:
    router = APIRouter(tags=["care-wellness-pulse"])

    @router.get("/horses/{horse_id}/wellness-pulse")
    async def wellness_pulse(horse_id: str, days: Optional[str] = None, user=Depends(get_current_user)):
        body = await pulse_.pulse(db, user=user, barn_id=resolve_barn_id(user), horse_id=horse_id, days=days)
        return JSONResponse(body, headers={"Cache-Control": "no-store, private"})

    return router

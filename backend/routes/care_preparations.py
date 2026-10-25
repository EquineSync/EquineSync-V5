"""Care preparation records (FF-09-R002). See core/care_preparations.py.

Mounted only when ``CARE_PREPARATION_ENABLED`` is true for the environment.
Barn staff record preparations; the same staff read them back by horse.
"""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request

from core import audit
from core import barn_scope
from core import care_preparations as prep
from core.provider_access import is_provider_user
from core.tenancy import resolve_barn_id


def build_router(*, db, get_current_user) -> APIRouter:
    router = APIRouter(tags=["care-preparations"])

    def _require_staff(user):
        if is_provider_user(user):
            raise HTTPException(403, "Preparation is barn staff work")
        barn_scope.require_barn_staff(user, "Barn staff record preparations")

    async def _horse(barn_id: str, horse_id: str):
        horse = await db.horses.find_one({"id": horse_id, "barn_id": barn_id}, {"_id": 0, "id": 1, "barn_id": 1})
        if not horse:
            raise HTTPException(404, "Horse not found")
        return horse

    @router.post("/care-preparations")
    async def record_preparation(body: prep.PreparationIn, request: Request, user=Depends(get_current_user)):
        _require_staff(user)
        barn_id = resolve_barn_id(user)
        horse = await _horse(barn_id, body.horse_id)
        result = await prep.record_preparation(db, user=user, barn_id=barn_id, horse=horse, body=body)
        if not result["replayed"]:
            row = result["preparation"]
            await audit.record(action="care.preparation.recorded", user=user, barn_id=barn_id, request=request,
                               resource_type="care_preparation", resource_id=row["id"],
                               metadata={"horse_id": row["horse_id"], "task_id": row["task_id"],
                                         "outcome": row["outcome"]})
        return result

    @router.get("/horses/{horse_id}/care-preparations")
    async def list_preparations(horse_id: str, task_id: Optional[str] = None, user=Depends(get_current_user)):
        _require_staff(user)
        barn_id = resolve_barn_id(user)
        await _horse(barn_id, horse_id)
        return await prep.list_preparations(db, barn_id=barn_id, horse_id=horse_id, task_id=task_id)

    return router

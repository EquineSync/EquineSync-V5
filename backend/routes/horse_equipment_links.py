"""Links from a horse's equipment rows to the owner's tack (founder B7, phase 3). See core/horse_equipment_links.py.

Every route except ``capabilities`` answers 404 unless ``FACILITY_FEATURES``
names ``horse_equipment_links`` and ``owner_tack``.
"""
from __future__ import annotations

from typing import Any, Dict

from fastapi import APIRouter, Body, Depends, HTTPException, Request

from core import audit
from core import horse_equipment_links as hel


def build_router(*, db, get_current_user) -> APIRouter:
    router = APIRouter(tags=["horse-equipment-links"])
    root = "/horse-equipment-links"

    def _require_on() -> None:
        if not hel.enabled():
            raise HTTPException(404, "Not found")

    @router.get(f"{root}/capabilities")
    async def capabilities(user=Depends(get_current_user)):
        return {"enabled": hel.enabled()}

    @router.get(f"{root}/{{horse_id}}")
    async def links(horse_id: str, user=Depends(get_current_user)):
        _require_on()
        return await hel.links(db, user, horse_id)

    @router.get(f"{root}/{{horse_id}}/linkable")
    async def linkable(horse_id: str, user=Depends(get_current_user)):
        _require_on()
        return await hel.linkable(db, user, horse_id)

    @router.put(f"{root}/{{horse_id}}/{{equipment_id}}")
    async def set_link(horse_id: str, equipment_id: str, request: Request, body: Dict[str, Any] = Body(...),
                       user=Depends(get_current_user)):
        _require_on()
        row = await hel.set_link(db, user, horse_id, equipment_id, body)
        await audit.record(action="horse_equipment.linked" if row["owner_tack_item_id"] else "horse_equipment.unlinked",
                           user=user, request=request, resource_type="horse_equipment", resource_id=equipment_id,
                           outcome="success", status_code=200, metadata={"horse_id": horse_id}, _db=db)
        return row

    return router

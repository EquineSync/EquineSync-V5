"""Facility locations (FF-18). See core/facility_locations.py.

Every route except ``capabilities`` answers 404 unless ``FACILITY_FEATURES``
names ``locations``.
"""
from __future__ import annotations

from typing import Any, Dict

from fastapi import APIRouter, Body, Depends, HTTPException, Request

from core import audit
from core import facility_locations as fl


def build_router(*, db, get_current_user) -> APIRouter:
    router = APIRouter(tags=["facility-locations"])
    root = "/facility-locations"

    def _require_on() -> None:
        if not fl.enabled():
            raise HTTPException(404, "Not found")

    async def _audit(action: str, user, request: Request, resource_id: str, metadata: Dict[str, Any]) -> None:
        await audit.record(action=action, user=user, request=request, resource_type="facility_location",
                           resource_id=resource_id, outcome="success", status_code=200, metadata=metadata, _db=db)

    @router.get(f"{root}/capabilities")
    async def capabilities(user=Depends(get_current_user)):
        return await fl.capabilities(db, user)

    @router.get(root)
    async def list_locations(user=Depends(get_current_user)):
        _require_on()
        return await fl.list_locations(db, user)

    @router.post(root)
    async def create_location(request: Request, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        _require_on()
        row = await fl.create_location(db, user, body)
        if not row.pop("replayed"):
            await _audit("facility_location.created", user, request, row["id"], {"kind": row["kind"], "parent_id": row["parent_id"]})
        return row

    @router.patch(f"{root}/{{location_id}}")
    async def update_location(location_id: str, request: Request, body: Dict[str, Any] = Body(...),
                              user=Depends(get_current_user)):
        _require_on()
        row = await fl.update_location(db, user, location_id, body)
        await _audit("facility_location.updated", user, request, row["id"],
                     {"status": row["status"], "version": row["version"], "notified": row.get("notified")})
        return row

    @router.post(f"{root}/placements")
    async def save_new_placement(body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        _require_on()
        from core import facility_placements
        return await facility_placements.save(db, user, body)

    @router.put(f"{root}/placements/{{placement_id}}")
    async def revise_placement(placement_id: str, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        _require_on()
        from core import facility_placements
        return await facility_placements.save(db, user, body, placement_id)

    return router

"""Arena resources (FF-19). See core/arena_resources.py.

Every route except ``capabilities`` answers 404 unless ``FACILITY_FEATURES``
names ``arena_resources``.
"""
from __future__ import annotations

from typing import Any, Dict

from fastapi import APIRouter, Body, Depends, HTTPException, Request

from core import arena_resources as ar
from core import audit


def build_router(*, db, get_current_user) -> APIRouter:
    router = APIRouter(tags=["arena-resources"])
    root = "/arena-resources"

    def _require_on() -> None:
        if not ar.enabled():
            raise HTTPException(404, "Not found")

    async def _audit(action: str, user, request: Request, resource_id: str, metadata: Dict[str, Any]) -> None:
        await audit.record(action=action, user=user, request=request, resource_type="arena_resource",
                           resource_id=resource_id, outcome="success", status_code=200, metadata=metadata, _db=db)

    @router.get(f"{root}/capabilities")
    async def capabilities(user=Depends(get_current_user)):
        return await ar.capabilities(db, user)

    @router.get(root)
    async def list_resources(user=Depends(get_current_user)):
        _require_on()
        return await ar.list_resources(db, user)

    @router.post(root)
    async def create_resource(request: Request, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        _require_on()
        row = await ar.create_resource(db, user, body)
        if not row.pop("replayed"):
            await _audit("arena_resource.saved", user, request, row["id"],
                         {"booking_mode": row["booking_mode"], "capacity_limit": row["capacity_limit"]})
        return row

    @router.patch(f"{root}/{{resource_id}}")
    async def update_resource(resource_id: str, request: Request, body: Dict[str, Any] = Body(...),
                              user=Depends(get_current_user)):
        _require_on()
        row = await ar.update_resource(db, user, resource_id, body)
        await _audit("arena_resource.updated", user, request, row["id"],
                     {"booking_mode": row["booking_mode"], "capacity_limit": row["capacity_limit"],
                      "active": row.get("active"), "version": row["version"]})
        return row

    @router.post(f"{root}/recurrence-preview")
    async def recurrence_preview(body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        _require_on()
        return await ar.recurrence_preview(db, user, body)

    return router

"""Tack setups (FF-25-R001/R003). See core/tack_setups.py.

Every route except ``capabilities`` answers 404 unless ``FACILITY_FEATURES``
names ``tack_setups``.
"""
from __future__ import annotations

from typing import Any, Dict

from fastapi import APIRouter, Body, Depends, HTTPException, Request

from core import audit
from core import tack_setups as ts


def build_router(*, db, get_current_user) -> APIRouter:
    router = APIRouter(tags=["tack-setups"])
    root = "/tack-setups"

    def _require_on() -> None:
        if not ts.enabled():
            raise HTTPException(404, "Not found")

    @router.get(f"{root}/capabilities")
    async def capabilities(user=Depends(get_current_user)):
        on = ts.enabled()
        return {"enabled": on, "unavailable": dict(ts.UNAVAILABLE) if on else {}}

    @router.get(f"{root}/riders")
    async def riders(horse_id: str, user=Depends(get_current_user)):
        """Who this person may share a setup for this horse with: the horse's
        riders, or (management) any current rider of the barn."""
        _require_on()
        from core.tenancy import resolve_barn_id
        barn_id = resolve_barn_id(user)
        horse = await ts._horse(db, barn_id, horse_id)
        if not await ts.may_manage_horse(db, user, barn_id, horse["id"]):
            return []
        return [{"id": rid, "name": name} for rid, name in sorted((await ts.shareable_riders(db, user, barn_id, horse)).items(), key=lambda x: x[1])]

    @router.get(f"{root}/shared")
    async def shared(user=Depends(get_current_user)):
        _require_on()
        return await ts.shared_with_me(db, user)

    @router.get(root)
    async def for_horse(horse_id: str, user=Depends(get_current_user)):
        _require_on()
        return await ts.list_for_horse(db, user, horse_id)

    @router.post(root)
    async def create(request: Request, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        _require_on()
        row = await ts.create(db, user, body)
        if not row.pop("replayed"):
            await audit.record(action="tack_setup.created", user=user, request=request, resource_type="tack_setup",
                               resource_id=row["id"], outcome="success", status_code=200,
                               metadata={"horse_id": row["horse_id"], "items": len(row["items"]), "shared": len(row["shared_with"])}, _db=db)
        return row

    @router.patch(f"{root}/{{setup_id}}")
    async def update(setup_id: str, request: Request, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        _require_on()
        row = await ts.update(db, user, setup_id, body)
        await audit.record(action="tack_setup.updated", user=user, request=request, resource_type="tack_setup",
                           resource_id=row["id"], outcome="success", status_code=200,
                           metadata={"version": row["version"], "archived": body.get("archive") is True}, _db=db)
        return row

    return router

"""Who owns an equipment item, on the item's record (founder B7). See core/equipment_ownership.py.

Every route except ``capabilities`` answers 404 unless ``FACILITY_FEATURES``
names ``equipment_owner``.
"""
from __future__ import annotations

from typing import Any, Dict

from fastapi import APIRouter, Body, Depends, HTTPException, Request

from core import audit
from core import equipment_ownership as eo
from core.permissions import require_capability


def build_router(*, db, get_current_user) -> APIRouter:
    router = APIRouter(tags=["equipment-ownership"])
    root = "/equipment-ownership"

    def _require_on() -> None:
        if not eo.enabled():
            raise HTTPException(404, "Not found")

    @router.get(f"{root}/capabilities")
    async def capabilities(user=Depends(get_current_user)):
        on = eo.enabled()
        return {"enabled": on, "may_set": on and eo._role(user) in eo.MANAGERS, "kinds": ["barn"] if on else [],
                "unavailable": dict(eo.UNAVAILABLE) if on else {}}

    @router.get(f"{root}/unresolved", dependencies=[Depends(require_capability("operations:read", get_current_user))])
    async def unresolved(user=Depends(get_current_user)):
        """Items whose loan settings name a client owner the item's record does not carry."""
        _require_on()
        return await eo.unresolved(db, user)

    @router.get(f"{root}/items/{{item_id}}", dependencies=[Depends(require_capability("operations:read", get_current_user))])
    async def get_owner(item_id: str, user=Depends(get_current_user)):
        _require_on()
        return await eo.get(db, user, item_id)

    @router.put(f"{root}/items/{{item_id}}")
    async def set_owner(item_id: str, request: Request, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        _require_on()
        row = await eo.set_owner(db, user, item_id, body)
        if row["version"] == body.get("version"):
            return row  # already recorded: nothing changed, nothing to audit
        await audit.record(action="equipment.owner_recorded", user=user, request=request, resource_type="equipment_item",
                           resource_id=item_id, outcome="success", status_code=200,
                           metadata={"kind": row["kind"], "version": row["version"]}, _db=db)
        return row

    return router

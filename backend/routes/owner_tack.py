"""A person's own tack list (founder B7, phase 1). See core/owner_tack.py.

Every route except ``capabilities`` answers 404 unless ``FACILITY_FEATURES``
names ``owner_tack``.
"""
from __future__ import annotations

from typing import Any, Dict

from fastapi import APIRouter, Body, Depends, HTTPException, Request

from core import audit
from core import owner_tack as ot


def build_router(*, db, get_current_user) -> APIRouter:
    router = APIRouter(tags=["owner-tack"])
    root = "/owner-tack"

    def _require_on() -> None:
        if not ot.enabled():
            raise HTTPException(404, "Not found")

    async def _audit(action: str, user, request: Request, item_id: str, **metadata: Any) -> None:
        await audit.record(action=action, user=user, request=request, resource_type="owner_tack_item", resource_id=item_id,
                           outcome="success", status_code=200, metadata=metadata, _db=db)

    @router.get(f"{root}/capabilities")
    async def capabilities(user=Depends(get_current_user)):
        on = ot.enabled()
        from core import barn_scope
        return {"enabled": on, "categories": list(ot.CATEGORIES) if on else [], "conditions": list(ot.CONDITIONS) if on else [],
                "may_see_barn_list": on and barn_scope.is_barn_staff(user)}

    @router.get(root)
    async def mine(user=Depends(get_current_user)):
        _require_on()
        return await ot.list_mine(db, user)

    @router.get(f"{root}/kept-here")
    async def kept_here(user=Depends(get_current_user)):
        _require_on()
        return await ot.kept_here(db, user)

    @router.post(root)
    async def create(request: Request, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        _require_on()
        row = await ot.create(db, user, body)
        if not row["replayed"]:
            await _audit("owner_tack.created", user, request, row["id"], category=row["category"],
                         kept_at=bool(row["kept_at_barn_id"]))
        return row

    @router.patch(f"{root}/{{item_id}}")
    async def update(item_id: str, request: Request, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        _require_on()
        row = await ot.update(db, user, item_id, body)
        await _audit("owner_tack.updated", user, request, item_id, version=row["version"])
        return row

    @router.post(f"{root}/{{item_id}}/archive")
    async def archive(item_id: str, request: Request, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        _require_on()
        row = await ot.archive(db, user, item_id, body)
        await _audit("owner_tack.archived", user, request, item_id)
        return row

    return router

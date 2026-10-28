"""A person's own tack list (founder B7, phase 1). See core/owner_tack.py.

Every route except ``capabilities`` answers 404 unless ``FACILITY_FEATURES``
names ``owner_tack``. ``for_user_id`` (founder B7-5): a verified guardian reads and
manages a minor's list; a minor reads their own (core/guardian_lists.py).
"""
from __future__ import annotations

from typing import Any, Dict, Optional

from fastapi import APIRouter, Body, Depends, HTTPException, Request

from core import audit
from core import guardian_lists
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
                "may_see_barn_list": on and barn_scope.is_barn_staff(user),
                "read_only": on and await guardian_lists.is_minor(db, user),
                "managed_minors": await guardian_lists.minors_for(db, user) if on else []}

    @router.get(root)
    async def mine(for_user_id: Optional[str] = None, user=Depends(get_current_user)):
        _require_on()
        return await ot.list_mine(db, await guardian_lists.list_owner(db, user, for_user_id, write=False))

    @router.get(f"{root}/kept-here")
    async def kept_here(user=Depends(get_current_user)):
        _require_on()
        return await ot.kept_here(db, user)

    @router.post(root)
    async def create(request: Request, body: Dict[str, Any] = Body(...), for_user_id: Optional[str] = None,
                     user=Depends(get_current_user)):
        _require_on()
        owner = await guardian_lists.list_owner(db, user, for_user_id, write=True)
        row = await ot.create(db, owner, body)
        if not row["replayed"]:
            await _audit("owner_tack.created", user, request, row["id"], category=row["category"],
                         kept_at=bool(row["kept_at_barn_id"]), owner_user_id=owner.get("id"))
        return row

    @router.patch(f"{root}/{{item_id}}")
    async def update(item_id: str, request: Request, body: Dict[str, Any] = Body(...), for_user_id: Optional[str] = None,
                     user=Depends(get_current_user)):
        _require_on()
        owner = await guardian_lists.list_owner(db, user, for_user_id, write=True)
        row = await ot.update(db, owner, item_id, body)
        await _audit("owner_tack.updated", user, request, item_id, version=row["version"], owner_user_id=owner.get("id"))
        return row

    @router.post(f"{root}/{{item_id}}/archive")
    async def archive(item_id: str, request: Request, body: Dict[str, Any] = Body(...), for_user_id: Optional[str] = None,
                      user=Depends(get_current_user)):
        _require_on()
        owner = await guardian_lists.list_owner(db, user, for_user_id, write=True)
        row = await ot.archive(db, owner, item_id, body)
        await _audit("owner_tack.archived", user, request, item_id, owner_user_id=owner.get("id"))
        return row

    return router

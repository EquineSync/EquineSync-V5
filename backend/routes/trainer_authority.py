"""The horse owner's grants to a trainer (C72, slice a). See core/trainer_authority.py.

Every route except ``capabilities`` answers 404 unless ``FACILITY_FEATURES`` names ``trainer_authority``.
"""
from __future__ import annotations

from typing import Any, Dict

from fastapi import APIRouter, Body, Depends, HTTPException, Request

from core import audit
from core import trainer_authority as ta
from core.tenancy import resolve_barn_id


def build_router(*, db, get_current_user) -> APIRouter:
    router = APIRouter(tags=["trainer-authority"])
    root = "/trainer-authority"

    def _require_on() -> None:
        if not ta.enabled():
            raise HTTPException(404, "Not found")

    async def _audit(action: str, user, request: Request, row: Dict[str, Any]) -> None:
        await audit.record(action=action, user=user, request=request, barn_id=resolve_barn_id(user),
                           resource_type="trainer_horse_grant", resource_id=row["id"], outcome="success", status_code=200,
                           metadata={"horse_id": row["horse_id"], "trainer_user_id": row["trainer_user_id"],
                                     "kind": row["kind"]}, _db=db)

    @router.get(f"{root}/capabilities")
    async def capabilities(user=Depends(get_current_user)):
        on = ta.enabled()
        return {"enabled": on, "kinds": [{"kind": k, "label": v} for k, v in ta.KINDS.items()] if on else []}

    @router.get(f"{root}/horses/{{horse_id}}/grants")
    async def list_grants(horse_id: str, user=Depends(get_current_user)):
        _require_on()
        return {"grants": await ta.list_grants(db, resolve_barn_id(user), user, horse_id)}

    @router.post(f"{root}/horses/{{horse_id}}/grants")
    async def grant(horse_id: str, request: Request, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        _require_on()
        row = await ta.grant(db, resolve_barn_id(user), user, horse_id, body)
        if not row.get("replayed"):
            await _audit("trainer_authority.granted", user, request, row)
        return row

    @router.post(f"{root}/grants/{{grant_id}}/revoke")
    async def revoke(grant_id: str, request: Request, user=Depends(get_current_user)):
        _require_on()
        row = await ta.revoke(db, resolve_barn_id(user), user, grant_id)
        if not row.get("replayed"):
            await _audit("trainer_authority.revoked", user, request, row)
        return row

    return router

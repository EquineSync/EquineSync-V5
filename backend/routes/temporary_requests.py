"""routes/temporary_requests.py — guided temporary requests (FF-46-R005,
founder decision QR-077). See core/temporary_requests.py.

Every route but ``capabilities`` answers 404 unless ``PROVIDER_FEATURES`` names
``temporary_requests``.

Any signed-in person:
  GET  /temporary-requests/capabilities   whether temporary requests are switched on here; a horse's own
                                          read is 404 for a horse they can't see too, so it can't say

Horse side (the owner; the barn's management and the horse's trainer; staff with health:read):
  POST /horses/{horse_id}/temporary-requests                       the owner asks
  GET  /horses/{horse_id}/temporary-requests
  GET  /horses/{horse_id}/temporary-requests/options               the owner: whether they may ask, and the providers
                                                                   and documents a request could name
  POST /horses/{horse_id}/temporary-requests/{request_id}/decision  manager or trainer
  POST /horses/{horse_id}/temporary-requests/{request_id}/withdraw  the requester, while pending

Provider side:
  GET  /service-provider/temporary-requests   approved requests naming the provider
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from core import audit
from core import temporary_requests as tr
from core.horse_ledger_grants import is_removed_custodian
from core.leasee_grants import is_owner_of
from core.permissions import require_permission
from core.provider_access import is_provider_user
from core.tenancy import resolve_barn_id

HEALTH_READ = "health:read"


class AfterwardIn(BaseModel):
    mode: str = Field(..., max_length=20)
    arrangement: Optional[str] = Field(None, max_length=1000)


class CreateIn(BaseModel):
    kind: str = Field(..., max_length=20)
    requested: str = Field(..., min_length=1, max_length=300)
    start_date: str = Field(..., max_length=20)
    end_date: str = Field(..., max_length=20)
    instructions: Optional[str] = Field(None, max_length=2000)
    document_ids: List[str] = Field(default_factory=list, max_length=tr.MAX_DOCUMENTS)
    afterward: AfterwardIn
    provider_user_id: Optional[str] = Field(None, max_length=120)


class DecisionIn(BaseModel):
    decision: str = Field(..., max_length=30)
    approved_arrangement: Optional[str] = Field(None, max_length=1000)
    start_date: Optional[str] = Field(None, max_length=20)
    end_date: Optional[str] = Field(None, max_length=20)
    reason: Optional[str] = Field(None, max_length=1000)


def build_router(*, db, get_current_user) -> APIRouter:
    router = APIRouter(tags=["temporary-requests"])

    def _enabled() -> None:
        if not tr.enabled():
            raise HTTPException(404, "Not found")

    gated = [Depends(_enabled)]

    async def _horse(user, horse_id: str) -> Dict[str, Any]:
        if is_provider_user(user):
            raise HTTPException(403, "Providers read temporary requests through /service-provider/temporary-requests")
        horse = await db.horses.find_one({"id": horse_id}, {"_id": 0})
        if horse and is_owner_of(user, horse):
            return horse
        # FD-27: a custodian the owner removed gets the same 404 as another barn's horse.
        if not horse or horse.get("barn_id") != resolve_barn_id(user) or is_removed_custodian(user, horse):
            raise HTTPException(404, "Horse not found")
        if not tr.may_decide(user, horse):  # deciders (barn owners included) read what they decide
            require_permission(user, HEALTH_READ)
        return horse

    async def _audit(action: str, user, request: Request, row: Dict[str, Any], **metadata: Any) -> None:
        await audit.record(action=f"temporary_request.{action}", user=user, request=request,
                           barn_id=row.get("barn_id"), resource_type="temporary_request", resource_id=row["id"],
                           metadata={"horse_id": row.get("horse_id"), "kind": row.get("kind"), **metadata})

    @router.get("/temporary-requests/capabilities")
    async def capabilities(user=Depends(get_current_user)):
        return {"available": tr.enabled()}

    @router.post("/horses/{horse_id}/temporary-requests", status_code=201, dependencies=gated)
    async def create(horse_id: str, body: CreateIn, request: Request, user=Depends(get_current_user)):
        row = await tr.create(db, user, await _horse(user, horse_id), body.model_dump())
        await _audit("created", user, request, row)
        return row

    @router.get("/horses/{horse_id}/temporary-requests", dependencies=gated)
    async def for_horse(horse_id: str, user=Depends(get_current_user)):
        return {"items": await tr.for_horse(db, await _horse(user, horse_id), user)}

    @router.get("/horses/{horse_id}/temporary-requests/options", dependencies=gated)
    async def options(horse_id: str, user=Depends(get_current_user)):
        return await tr.options(db, user, await _horse(user, horse_id))

    @router.post("/horses/{horse_id}/temporary-requests/{request_id}/decision", dependencies=gated)
    async def decide(horse_id: str, request_id: str, body: DecisionIn, request: Request,
                     user=Depends(get_current_user)):
        row = await tr.decide(db, user, await _horse(user, horse_id), request_id, body.model_dump())
        await _audit("decided", user, request, row, status=row["status"])
        return row

    @router.post("/horses/{horse_id}/temporary-requests/{request_id}/withdraw", dependencies=gated)
    async def withdraw(horse_id: str, request_id: str, request: Request, user=Depends(get_current_user)):
        row = await tr.withdraw(db, user, await _horse(user, horse_id), request_id)
        await _audit("withdrawn", user, request, row)
        return row

    @router.get("/service-provider/temporary-requests", dependencies=gated)
    async def for_provider(user=Depends(get_current_user)):
        if not is_provider_user(user):
            raise HTTPException(403, "Service provider account required")
        return {"items": await tr.for_provider(db, user)}

    return router

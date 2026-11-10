"""routes/provider_visit_requests.py — service-visit requests with preferred timing
and a response deadline (FF-26-R003). See core/provider_visit_requests.py.

All routes 404 unless ``PROVIDER_FEATURES`` names ``visit_requests``.

The horse's owner, or the barn's management:
  POST /provider-visit-requests                              optional operation_id; source (management only)
  GET  /me/provider-visit-requests
  GET  /provider-visit-requests/{request_id}                 the requester, or any of the barn's management
                                                             for a request its management made
  POST /me/provider-visit-requests/{request_id}/withdraw     likewise

The provider:
  GET  /service-provider/visit-requests
  POST /service-provider/visit-requests/{request_id}/accept    plans the visit (optional timing)
  POST /service-provider/visit-requests/{request_id}/decline   with a reason
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from core import audit
from core import provider_visit_requests as vr
from core import provider_visits as pv
from core.provider_entitlements import require_provider_capability


class RequestIn(BaseModel):
    provider_user_id: str = Field(..., min_length=1, max_length=120)
    horse_ids: List[str] = Field(..., max_length=40)
    category: str = Field(..., max_length=40)
    service: str = Field(..., max_length=400)
    preferred_timing: Dict[str, Any]
    respond_by: str = Field(..., max_length=40)
    note: Optional[str] = Field(None, max_length=4000)
    operation_id: Optional[str] = Field(None, max_length=120)
    source: Optional[Dict[str, Any]] = None


class AcceptIn(BaseModel):
    timing: Optional[Dict[str, Any]] = None


class DeclineIn(BaseModel):
    reason: str = Field(..., max_length=2000)


def build_router(*, db, get_current_user) -> APIRouter:
    router = APIRouter(tags=["provider-visit-requests"])

    def _enabled() -> None:
        if not vr.enabled():
            raise HTTPException(404, "Not found")

    gated = [Depends(_enabled)]

    async def _audit(action: str, user, request: Request, row) -> None:
        await audit.record(action=f"provider_visit_request.{action}", user=user, request=request,
                           barn_id=row.get("barn_id"), resource_type="provider_visit_request", resource_id=row["id"],
                           metadata={"provider_user_id": row.get("provider_user_id"), "status": row.get("status"),
                                     "visit_id": row.get("visit_id")})

    @router.post("/provider-visit-requests", status_code=201, dependencies=gated)
    async def create(body: RequestIn, request: Request, user=Depends(get_current_user)):
        row = await vr.create(db, user, body.model_dump())
        if not row.get("replayed"):   # a retry under the same operation_id was recorded the first time
            await _audit("created", user, request, row)
        return row

    @router.get("/me/provider-visit-requests", dependencies=gated)
    async def mine(user=Depends(get_current_user)):
        return {"items": await vr.mine(db, user)}

    @router.get("/provider-visit-requests/{request_id}", dependencies=gated)
    async def get_one(request_id: str, user=Depends(get_current_user)):
        return await vr.get(db, user, request_id)

    @router.post("/me/provider-visit-requests/{request_id}/withdraw", dependencies=gated)
    async def withdraw(request_id: str, request: Request, user=Depends(get_current_user)):
        row = await vr.withdraw(db, user, request_id)
        await _audit("withdrawn", user, request, row)
        return row

    @router.get("/service-provider/visit-requests", dependencies=gated)
    async def provider_list(user=Depends(get_current_user)):
        return {"items": await vr.for_provider(db, user)}

    @router.post("/service-provider/visit-requests/{request_id}/accept", dependencies=gated)
    async def accept(request_id: str, request: Request, body: Optional[AcceptIn] = None,
                     user=Depends(get_current_user)):
        # Planning is a Premium capability, as for a visit planned directly (routes/provider_visits.py).
        await require_provider_capability(db, user, pv.CAPABILITY, request=request,
                                          resource_type="provider_visit_request", resource_id=request_id)
        row, newly = await vr.accept(db, user, request_id, timing=(body.timing if body else None))
        if newly:
            await _audit("accepted", user, request, row)
            await audit.record(action="provider.visit.planned", user=user, request=request,
                               barn_id=row.get("barn_id"), resource_type="provider_visit",
                               resource_id=row["visit_id"], metadata={"horse_ids": row.get("horse_ids"),
                                                                      "visit_request_id": row["id"]})
        return row

    @router.post("/service-provider/visit-requests/{request_id}/decline", dependencies=gated)
    async def decline(request_id: str, body: DeclineIn, request: Request, user=Depends(get_current_user)):
        row = await vr.decline(db, user, request_id, reason=body.reason)
        await _audit("declined", user, request, row)
        return row

    return router

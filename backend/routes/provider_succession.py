"""routes/provider_succession.py — provider succession, part C: per-horse
consent (FF-46-R009; founder decision 27 Oct 2026, B17). See
core/provider_succession.py.

All routes 404 unless ``PROVIDER_FEATURES`` names ``succession``.

The departing provider:
  POST /service-provider/succession                       a handover date, and a successor (optional with
                                                          succession_naming: owners then name one)
  POST /service-provider/succession/provider              succession_naming: a current provider by email (in the
                                                          body, not the address), by name, to confirm
  GET  /service-provider/succession                       their handovers and each request's state
  POST /service-provider/succession/{succession_id}/cancel

The successor, on a horse whose owner accepted:
  GET  /service-provider/succession/received                                the horses handed over to them
  GET  /service-provider/succession/horses/{horse_id}/predecessor-records   labelled, read-only

The horse's current owner:
  GET  /me/succession-requests
  POST /me/succession-requests/{request_id}/decision      accept (their own grant) or decline
With succession_naming, on a request naming nobody (founder, 8 Nov 2026):
  POST /me/succession-requests/{request_id}/provider          a current provider by email, by name, to confirm
  POST /me/succession-requests/{request_id}/name              name them: accepting a handover to them
  POST /me/succession-requests/{request_id}/later             stop asking this person; any of them can name later

Platform staff (super_admin, platform_admin):
  POST /admin/provider-successions/run                    end the predecessor's grants on due handovers
"""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from core import audit
from core import provider_succession as ps
from core.permissions import require_platform_role


class StartIn(BaseModel):
    successor_user_id: Optional[str] = Field(None, max_length=120)   # optional with succession_naming
    handover_on: str = Field(..., max_length=10)
    note: Optional[str] = Field(None, max_length=4000)   # trimmed and limited to 2000 in core


class DecisionIn(BaseModel):
    decision: str = Field(..., max_length=20)


class LookupIn(BaseModel):
    email: str = Field(..., max_length=320)


class NameIn(BaseModel):
    provider_user_id: str = Field(..., min_length=1, max_length=120)


def build_router(*, db, get_current_user) -> APIRouter:
    router = APIRouter(tags=["provider-succession"])

    def _enabled() -> None:
        if not ps.enabled():
            raise HTTPException(404, "Not found")

    gated = [Depends(_enabled)]

    @router.post("/service-provider/succession", status_code=201, dependencies=gated)
    async def start(body: StartIn, request: Request, user=Depends(get_current_user)):
        row = await ps.start(db, user, body.model_dump())
        await audit.record(action="provider_succession.started", user=user, request=request,
                           resource_type="provider_succession", resource_id=row["id"],
                           metadata={"successor_user_id": row["successor_user_id"], "requests": row["requests"],
                                     "horse_ids": row["requested_horse_ids"], "handover_on": row["handover_on"]})
        return row

    @router.post("/service-provider/succession/provider", dependencies=gated)
    async def find_successor(body: LookupIn, user=Depends(get_current_user)):
        return await ps.find_successor(db, user, body.email)

    @router.get("/service-provider/succession", dependencies=gated)
    async def mine(user=Depends(get_current_user)):
        return await ps.mine(db, user)

    @router.post("/service-provider/succession/{succession_id}/cancel", dependencies=gated)
    async def cancel(succession_id: str, request: Request, user=Depends(get_current_user)):
        out = await ps.cancel(db, user, succession_id)
        await audit.record(action="provider_succession.cancelled", user=user, request=request,
                           resource_type="provider_succession", resource_id=succession_id,
                           metadata={"withdrawn": out["withdrawn"]})
        return out

    @router.get("/service-provider/succession/received", dependencies=gated)
    async def received(user=Depends(get_current_user)):
        return await ps.received(db, user)

    @router.get("/service-provider/succession/horses/{horse_id}/predecessor-records", dependencies=gated)
    async def predecessor_records(horse_id: str, user=Depends(get_current_user)):
        return await ps.predecessor_records(db, user, horse_id)

    @router.get("/me/succession-requests", dependencies=gated)
    async def owner_requests(horse_id: Optional[str] = None, user=Depends(get_current_user)):
        return {"items": await ps.owner_requests(db, user, horse_id)}

    @router.post("/me/succession-requests/{request_id}/decision", dependencies=gated)
    async def decide(request_id: str, body: DecisionIn, request: Request, user=Depends(get_current_user)):
        out = await ps.decide(db, user, request_id, decision=body.decision, request=request)
        await audit.record(action=f"provider_succession.request_{out['status']}", user=user, request=request,
                           resource_type="provider_succession_request", resource_id=request_id,
                           metadata={"horse_id": out["horse_id"]})
        return out

    @router.post("/me/succession-requests/{request_id}/provider", dependencies=gated)
    async def find_for_request(request_id: str, body: LookupIn, user=Depends(get_current_user)):
        return await ps.find_for_request(db, user, request_id, body.email)

    @router.post("/me/succession-requests/{request_id}/name", dependencies=gated)
    async def name(request_id: str, body: NameIn, request: Request, user=Depends(get_current_user)):
        out = await ps.name(db, user, request_id, body.provider_user_id, request=request)
        await audit.record(action="provider_succession.request_named", user=user, request=request,
                           resource_type="provider_succession_request", resource_id=request_id,
                           metadata={"horse_id": out["horse_id"], "provider_user_id": body.provider_user_id})
        return out

    @router.post("/me/succession-requests/{request_id}/later", dependencies=gated)
    async def later(request_id: str, request: Request, user=Depends(get_current_user)):
        out = await ps.later(db, user, request_id)
        await audit.record(action="provider_succession.request_later", user=user, request=request,
                           resource_type="provider_succession_request", resource_id=request_id,
                           metadata={"horse_id": out["horse_id"]})
        return out

    @router.post("/admin/provider-successions/run", dependencies=gated)
    async def run_handovers(request: Request, user=Depends(get_current_user)):
        require_platform_role(user, "super_admin", "platform_admin")
        out = await ps.run_handovers(db)
        await audit.record(action="provider_succession.handover_pass", user=user, request=request,
                           resource_type="provider_succession", resource_id="pass", metadata=out)
        return out

    return router

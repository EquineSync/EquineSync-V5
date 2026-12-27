"""routes/service_openings.py — service-specific openings, interest queues and
accountable offers (FF-46-R003, FF-46-R004). See core/service_openings.py.

Every route but ``capabilities`` answers 404 unless ``PROVIDER_FEATURES`` names
``service_openings``.

  GET  /service-openings/capabilities                      whether openings are switched on here
  GET  /service-openings                                   the barn's openings this user may manage
  POST /service-openings                                   open a service with a capacity
  GET  /service-openings/{id}                              queue, places held and free
  POST /service-openings/{id}/close
  POST /service-openings/{id}/interests                    record an interest
  POST /service-openings/{id}/interests/{iid}/offer        offer a place (deadline optional)
  POST /service-openings/{id}/interests/{iid}/answer       record accept or decline
  POST /service-openings/{id}/interests/{iid}/withdraw-offer
"""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from core import audit
from core import service_openings as so


class OpeningIn(BaseModel):
    service: str = Field(..., max_length=20)
    label: Optional[str] = Field(None, max_length=120)
    capacity: int
    starts_on: Optional[str] = Field(None, max_length=20)


class InterestIn(BaseModel):
    contact_name: str = Field(..., min_length=1, max_length=120)
    contact_email: Optional[str] = Field(None, max_length=200)
    user_id: Optional[str] = Field(None, max_length=120)
    horse_id: Optional[str] = Field(None, max_length=120)
    rider_id: Optional[str] = Field(None, max_length=120)
    desired_start: Optional[str] = Field(None, max_length=20)
    desired_end: Optional[str] = Field(None, max_length=20)
    needs: Optional[str] = Field(None, max_length=2000)
    priority: str = "normal"


class OfferIn(BaseModel):
    deadline: Optional[str] = Field(None, max_length=40)
    exception_reason: Optional[str] = Field(None, max_length=500)


class AnswerIn(BaseModel):
    accepted: bool
    note: Optional[str] = Field(None, max_length=500)


class WithdrawIn(BaseModel):
    reason: Optional[str] = Field(None, max_length=500)


def build_router(*, db, get_current_user) -> APIRouter:
    router = APIRouter(prefix="/service-openings", tags=["service-openings"])

    def _enabled() -> None:
        if not so.enabled():
            raise HTTPException(404, "Not found")

    gated = [Depends(_enabled)]

    async def _audit(action, user, request, resource_id, **metadata):
        await audit.record(action=f"service_opening.{action}", user=user, request=request,
                           resource_type="service_opening", resource_id=resource_id, metadata=metadata)

    @router.get("/capabilities")  # before /{opening_id}, which would read the word as an opening
    async def capabilities(user=Depends(get_current_user)):
        return {"available": so.enabled()}

    @router.get("", dependencies=gated)
    async def list_openings(user=Depends(get_current_user)):
        return {"items": await so.list_openings(db, user)}

    @router.post("", status_code=201, dependencies=gated)
    async def create(body: OpeningIn, request: Request, user=Depends(get_current_user)):
        row = await so.create_opening(db, user, service=body.service, label=body.label or "",
                                      capacity=body.capacity, starts_on=body.starts_on)
        await _audit("opened", user, request, row["id"], service=row["service"], capacity=row["capacity"])
        return await so.get_opening(db, user, row["id"])

    @router.get("/{opening_id}", dependencies=gated)
    async def get(opening_id: str, user=Depends(get_current_user)):
        return await so.get_opening(db, user, opening_id)

    @router.post("/{opening_id}/close", dependencies=gated)
    async def close(opening_id: str, request: Request, user=Depends(get_current_user)):
        out = await so.close_opening(db, user, opening_id)
        await _audit("closed", user, request, opening_id)
        return out

    @router.post("/{opening_id}/interests", status_code=201, dependencies=gated)
    async def add_interest(opening_id: str, body: InterestIn, request: Request, user=Depends(get_current_user)):
        row = await so.add_interest(db, user, opening_id, **body.model_dump())
        await _audit("interest_recorded", user, request, opening_id, interest_id=row["id"])
        return row

    @router.post("/{opening_id}/interests/{interest_id}/offer", dependencies=gated)
    async def offer(opening_id: str, interest_id: str, body: OfferIn, request: Request,
                    user=Depends(get_current_user)):
        row = await so.make_offer(db, user, opening_id, interest_id, deadline=body.deadline,
                                  exception_reason=body.exception_reason)
        await _audit("offered", user, request, opening_id, interest_id=interest_id,
                     exception=bool((row.get("offer") or {}).get("exception_reason")))
        return row

    @router.post("/{opening_id}/interests/{interest_id}/answer", dependencies=gated)
    async def answer(opening_id: str, interest_id: str, body: AnswerIn, request: Request,
                     user=Depends(get_current_user)):
        row = await so.record_answer(db, user, opening_id, interest_id, accepted=body.accepted, note=body.note)
        await _audit("accepted" if body.accepted else "declined", user, request, opening_id, interest_id=interest_id)
        return row

    @router.post("/{opening_id}/interests/{interest_id}/withdraw-offer", dependencies=gated)
    async def withdraw_offer(opening_id: str, interest_id: str, request: Request, body: Optional[WithdrawIn] = None,
                             user=Depends(get_current_user)):
        row = await so.withdraw_offer(db, user, opening_id, interest_id, reason=(body or WithdrawIn()).reason)
        await _audit("offer_withdrawn", user, request, opening_id, interest_id=interest_id)
        return row

    return router

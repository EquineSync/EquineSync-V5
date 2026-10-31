"""routes/provider_service_closure.py — service versus financial closure (FF-46-R008; founder
adoption 27 Oct 2026 and answer 31 Oct 2026). See core/provider_service_closure.py.

All routes 404 unless ``PROVIDER_FEATURES`` names ``service_closure``.

The horse's current adult owner, or a minor owner's verified guardian:
  GET  /horses/{horse_id}/provider-visits/{visit_id}/closure     service state and money state, side by side
  POST /horses/{horse_id}/provider-visits/{visit_id}/question    ask the visit's provider (a message)
  POST /horses/{horse_id}/provider-visits/{visit_id}/concern     raise a concern (a service complaint)
"""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from core import audit
from core import provider_service_closure as sc


class QuestionIn(BaseModel):
    text: str = Field(..., min_length=1, max_length=8000)   # trimmed and limited to 4000 in core


class ConcernIn(BaseModel):
    summary: str = Field(..., min_length=1, max_length=2000)   # the dispute intake keeps 2000
    operation_id: Optional[str] = Field(None, max_length=120)


def build_router(*, db, get_current_user) -> APIRouter:
    router = APIRouter(tags=["provider-service-closure"])

    def _enabled() -> None:
        if not sc.enabled():
            raise HTTPException(404, "Not found")

    gated = [Depends(_enabled)]

    @router.get("/horses/{horse_id}/provider-visits/{visit_id}/closure", dependencies=gated)
    async def closure(horse_id: str, visit_id: str, user=Depends(get_current_user)):
        return await sc.closure(db, user, visit_id, horse_id)

    @router.post("/horses/{horse_id}/provider-visits/{visit_id}/question", dependencies=gated)
    async def question(horse_id: str, visit_id: str, body: QuestionIn, request: Request,
                       user=Depends(get_current_user)):
        out = await sc.ask_question(db, user, visit_id, horse_id, body.text, request=request)
        await audit.record(action="provider_visit.question_asked", user=user, request=request,
                           resource_type="provider_visit", resource_id=visit_id,
                           metadata={"horse_id": horse_id, "message_id": out["message_id"]})
        return out

    @router.post("/horses/{horse_id}/provider-visits/{visit_id}/concern", dependencies=gated)
    async def concern(horse_id: str, visit_id: str, body: ConcernIn, request: Request,
                      user=Depends(get_current_user)):
        out = await sc.raise_concern(db, user, visit_id, horse_id, body.summary, operation_id=body.operation_id)
        await audit.record(action="provider_visit.concern_raised", user=user, request=request,
                           resource_type="provider_visit", resource_id=visit_id,
                           metadata={"horse_id": horse_id, "dispute_case_id": out.get("id")})
        return out

    return router

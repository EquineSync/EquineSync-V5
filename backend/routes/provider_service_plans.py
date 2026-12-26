"""routes/provider_service_plans.py — recurring provider service plans
(FF-46-R006; founder A25 with QR-103/104/106). See core/provider_service_plans.py
and core/agreement_lifecycle.py.

All routes 404 unless ``PROVIDER_FEATURES`` names ``service_plans``.

The provider:
  POST /service-provider/service-plans                         offer a plan for a horse they reach
  GET  /service-provider/service-plans
  GET  /service-provider/service-plans/settings                offer to new owners after a sale; range (not yet applied)
  PUT  /service-provider/service-plans/settings
The horse's owner:
  GET  /me/service-plans
Either party (checked live):
  GET  /service-plans/{plan_id}
  GET  /service-plans/{plan_id}/versions/{number}/compare
  POST /service-plans/{plan_id}/versions                       propose a change or a renewal
  POST /service-plans/{plan_id}/versions/{number}/decision     the other side accepts (terms_hash) or declines
  POST /service-plans/{plan_id}/versions/{number}/withdraw
  POST /service-plans/{plan_id}/end                            end on the agreed date
  POST /service-plans/{plan_id}/pauses
  POST /service-plans/{plan_id}/pauses/{pause_id}/decision     the other side accepts (effects_hash) or declines
  POST /service-plans/{plan_id}/pauses/{pause_id}/withdraw
  POST /service-plans/{plan_id}/pauses/{pause_id}/return       record the reviewed return, today
"""
from __future__ import annotations

from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from core import audit
from core import provider_service_plans as sp


class OfferIn(BaseModel):
    horse_id: str = Field(..., min_length=1, max_length=120)
    terms: Dict[str, Any]
    effective_from: str = Field(..., max_length=10)
    ends_on: Optional[str] = Field(None, max_length=10)
    continuation: Optional[str] = Field(None, max_length=20)
    continuation_terms: Optional[Dict[str, Any]] = None
    # A repeat under the same id returns the plan already made (core/provider_service_plans.offer). Optional, so a
    # copy of the app that sends none offers as before.
    operation_id: Optional[str] = Field(None, max_length=120)


class ProposeIn(BaseModel):
    terms: Dict[str, Any]
    effective_from: str = Field(..., max_length=10)
    ends_on: Optional[str] = Field(None, max_length=10)
    continuation: Optional[str] = Field(None, max_length=20)
    continuation_terms: Optional[Dict[str, Any]] = None
    supersede: bool = False


class DecisionIn(BaseModel):
    accept: bool
    terms_hash: Optional[str] = Field(None, max_length=64)


class PauseIn(BaseModel):
    starts_on: str = Field(..., max_length=10)
    expected_return_on: str = Field(..., max_length=10)
    effects: Dict[str, Any]
    end_date_effect_days: int = 0


class PauseDecisionIn(BaseModel):
    accept: bool
    effects_hash: Optional[str] = Field(None, max_length=64)


class SettingsIn(BaseModel):
    offer_to_new_owners: bool
    new_owner_range_miles: int = 75


class ReturnIn(BaseModel):
    review: str = Field(..., max_length=2000)


def build_router(*, db, get_current_user) -> APIRouter:
    router = APIRouter(tags=["provider-service-plans"])

    def _enabled() -> None:
        if not sp.enabled():
            raise HTTPException(404, "Not found")

    gated = [Depends(_enabled)]

    async def _audit(action: str, user, request: Request, plan: Dict[str, Any], **metadata) -> None:
        await audit.record(action=f"provider_service_plan.{action}", user=user, request=request,
                           barn_id=plan.get("barn_id"), resource_type="provider_service_plan",
                           resource_id=plan["id"], metadata={"horse_id": plan.get("subject_id"), **metadata})

    @router.post("/service-provider/service-plans", status_code=201, dependencies=gated)
    async def offer(body: OfferIn, request: Request, user=Depends(get_current_user)):
        plan = await sp.offer(db, user, body.model_dump())
        if not plan.pop("replayed", False):   # a repeat was audited when the plan was made
            await _audit("offered", user, request, plan)
        return plan

    @router.get("/service-provider/service-plans", dependencies=gated)
    async def provider_list(user=Depends(get_current_user)):
        return {"items": await sp.for_provider(db, user)}

    @router.get("/service-provider/service-plans/settings", dependencies=gated)
    async def get_settings(user=Depends(get_current_user)):
        if not sp.is_provider_user(user):
            raise HTTPException(403, "Service provider account required")
        return await sp.settings_for(db, user["id"])

    @router.put("/service-provider/service-plans/settings", dependencies=gated)
    async def put_settings(body: SettingsIn, request: Request, user=Depends(get_current_user)):
        out = await sp.save_settings(db, user, body.model_dump())
        await audit.record(action="provider_service_plan.settings_saved", user=user, request=request,
                           resource_type="provider_service_plan_settings", resource_id=user["id"],
                           metadata={k: out[k] for k in ("offer_to_new_owners", "new_owner_range_miles")})
        return out

    @router.get("/me/service-plans", dependencies=gated)
    async def owner_list(user=Depends(get_current_user)):
        return {"items": await sp.for_owner(db, user)}

    @router.get("/service-plans/{plan_id}", dependencies=gated)
    async def get_plan(plan_id: str, user=Depends(get_current_user)):
        return await sp.get(db, user, plan_id)

    @router.get("/service-plans/{plan_id}/versions/{number}/compare", dependencies=gated)
    async def compare(plan_id: str, number: int, user=Depends(get_current_user)):
        return await sp.compare(db, user, plan_id, number)

    @router.post("/service-plans/{plan_id}/versions", dependencies=gated)
    async def propose(plan_id: str, body: ProposeIn, request: Request, user=Depends(get_current_user)):
        plan = await sp.propose(db, user, plan_id, body.model_dump(exclude_unset=True))
        latest = plan["versions"][-1]
        await _audit("change_proposed", user, request, plan, version=latest["number"],
                     terms_ref=latest["terms_hash"])   # audit redacts any key naming a hash
        return plan

    @router.post("/service-plans/{plan_id}/versions/{number}/decision", dependencies=gated)
    async def decide(plan_id: str, number: int, body: DecisionIn, request: Request, user=Depends(get_current_user)):
        plan = await sp.decide(db, user, plan_id, number, accept=body.accept, terms_hash=body.terms_hash)
        await _audit("accepted" if body.accept else "declined", user, request, plan, version=number,
                     terms_ref=body.terms_hash if body.accept else None)
        return plan

    @router.post("/service-plans/{plan_id}/versions/{number}/withdraw", dependencies=gated)
    async def withdraw(plan_id: str, number: int, request: Request, user=Depends(get_current_user)):
        plan = await sp.withdraw(db, user, plan_id, number)
        await _audit("withdrawn", user, request, plan, version=number)
        return plan

    @router.get("/service-plans/{plan_id}/wrap-up", dependencies=gated)
    async def wrap_up(plan_id: str, user=Depends(get_current_user)):
        # FF-46-R007 S3: the plan's own provider reads the service-ending case linked to it, limited to their service
        # (core/horse_stays.for_provider). Behind service_ending_wrapup and HLC's service_ending_links as well.
        from core import horse_stays   # HLC's module (call time)
        return await horse_stays.for_provider(db, user, plan_id)

    @router.post("/service-plans/{plan_id}/end", dependencies=gated)
    async def end(plan_id: str, request: Request, user=Depends(get_current_user)):
        plan = await sp.end(db, user, plan_id)
        await _audit("ending", user, request, plan)
        return plan

    @router.post("/service-plans/{plan_id}/pauses", dependencies=gated)
    async def pause(plan_id: str, body: PauseIn, request: Request, user=Depends(get_current_user)):
        plan = await sp.propose_pause(db, user, plan_id, body.model_dump())
        await _audit("pause_proposed", user, request, plan)
        return plan

    @router.post("/service-plans/{plan_id}/pauses/{pause_id}/decision", dependencies=gated)
    async def pause_decision(plan_id: str, pause_id: str, body: PauseDecisionIn, request: Request,
                             user=Depends(get_current_user)):
        plan = await sp.decide_pause(db, user, plan_id, pause_id, accept=body.accept, effects_hash=body.effects_hash)
        await _audit("pause_accepted" if body.accept else "pause_declined", user, request, plan, pause_id=pause_id)
        return plan

    @router.post("/service-plans/{plan_id}/pauses/{pause_id}/withdraw", dependencies=gated)
    async def pause_withdraw(plan_id: str, pause_id: str, request: Request, user=Depends(get_current_user)):
        plan = await sp.withdraw_pause(db, user, plan_id, pause_id)
        await _audit("pause_withdrawn", user, request, plan, pause_id=pause_id)
        return plan

    @router.post("/service-plans/{plan_id}/pauses/{pause_id}/return", dependencies=gated)
    async def pause_return(plan_id: str, pause_id: str, body: ReturnIn, request: Request,
                           user=Depends(get_current_user)):
        plan = await sp.record_return(db, user, plan_id, pause_id, review=body.review)
        await _audit("returned", user, request, plan, pause_id=pause_id)
        return plan

    return router

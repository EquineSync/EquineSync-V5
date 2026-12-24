"""routes/provider_directory.py — the provider directory (FF-27-R001, R003,
R004, R005, R011; founder decision 27 Oct 2026, "Build dormant now"). See
core/provider_directory.py.

All routes 404 unless ``PROVIDER_FEATURES`` names ``directory`` (off through
the pilot). The review routes also need ``directory_reviews``, so listings can
be turned on without collecting reviews before the founder sets review rules.

Provider:
  GET  /service-provider/directory/listing            own listing, versions and restriction notices
  PUT  /service-provider/directory/listing/draft      write the draft: fields with per-field public flags
  POST /service-provider/directory/listing/submit     send the draft for review
  POST /service-provider/directory/listing/withdraw   leave search at once (revocable opt-in)
  POST /service-provider/directory/listing/appeal     the one written appeal of the restriction in force

Signed-in users:
  GET  /directory/providers                           search: category, state; one explained ordering
  POST /directory/providers/{listing_id}/reviews      leave a review (held until an admin publishes it)
  GET  /directory/providers/{listing_id}/reviews      a shown listing's published reviews (no name, no horse)
  GET  /directory/reviews/mine
  POST /directory/reviews/{review_id}/appeal          the one written appeal of a review that wasn't published

Platform reviewers (super_admin, platform_admin, support_admin; privileged session):
  GET  /admin/provider-directory/queue
  POST /admin/provider-directory/versions/{version_id}/decision   publish or reject, with a reason
  POST /admin/provider-directory/listings/{listing_id}/restrict   reason and notice
  POST /admin/provider-directory/listings/{listing_id}/lift
  GET  /admin/provider-directory/listings/{listing_id}/reviews
  POST /admin/provider-directory/reviews/{review_id}/decision     publish or reject a held review, with a reason
  POST /admin/provider-directory/appeals/{appeal_id}/decision     uphold or overturn an appeal, with a reason
"""
from __future__ import annotations

from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field

from core import audit, privileged_session
from core import provider_directory as pd
from core.permissions import require_platform_role


class DraftIn(BaseModel):
    fields: Dict[str, Any]


class DecisionIn(BaseModel):
    decision: str = Field(..., max_length=20)
    reason: str = Field(..., min_length=1, max_length=1000)


class RestrictIn(BaseModel):
    reason: str = Field(..., min_length=1, max_length=1000)
    notice: str = Field(..., min_length=1, max_length=1000)


class LiftIn(BaseModel):
    reason: str = Field(..., min_length=1, max_length=1000)


class AppealIn(BaseModel):
    text: str = Field(..., min_length=1, max_length=2000)


class AppealDecisionIn(BaseModel):
    outcome: str = Field(..., max_length=20)
    reason: str = Field(..., min_length=1, max_length=1000)


class ReviewIn(BaseModel):
    rating: Any  # checked strictly in core (a boolean is not a rating)
    text: Optional[str] = Field(None, max_length=2000)


def build_router(*, db, get_current_user) -> APIRouter:
    router = APIRouter(tags=["provider-directory"])

    def _enabled() -> None:
        if not pd.enabled():
            raise HTTPException(404, "Not found")

    gated = [Depends(_enabled)]

    def _reviews_enabled() -> None:
        if not pd.reviews_enabled():
            raise HTTPException(404, "Not found")

    reviews_gated = [Depends(_reviews_enabled)]

    def _reviewer(user, *, step_up: bool) -> None:
        # Q24-1: support admins read the queue and a listing's reviews; every step-up action (publish, reject,
        # restrict, lift) is a decision, made only by platform and super admins.
        require_platform_role(user, *(pd.DECIDER_ROLES if step_up else pd.QUEUE_ROLES))
        if step_up:
            privileged_session.enforce_step_up(user)  # P01-D (D-03 (4)): changes a provider's public standing

    async def _audit(action: str, user, request: Request, resource_type: str, resource_id: str, **meta: Any) -> None:
        await audit.record(action=f"provider_directory.{action}", user=user, request=request,
                           resource_type=resource_type, resource_id=resource_id, metadata=meta)

    @router.get("/service-provider/directory/listing", dependencies=gated)
    async def own(user=Depends(get_current_user)):
        return await pd.own(db, user)

    @router.put("/service-provider/directory/listing/draft", dependencies=gated)
    async def draft(body: DraftIn, request: Request, user=Depends(get_current_user)):
        row = await pd.save_draft(db, user, body.fields)
        await _audit("draft_saved", user, request, "provider_listing_version", row["id"])
        return row

    @router.post("/service-provider/directory/listing/submit", dependencies=gated)
    async def submit(request: Request, user=Depends(get_current_user)):
        row = await pd.submit(db, user)
        await _audit("submitted", user, request, "provider_listing_version", row["id"])
        return row

    @router.post("/service-provider/directory/listing/withdraw", dependencies=gated)
    async def withdraw(request: Request, user=Depends(get_current_user)):
        out = await pd.withdraw(db, user)
        await _audit("withdrawn", user, request, "provider_listing", out["listing"]["id"])
        return out

    @router.post("/service-provider/directory/listing/appeal", status_code=201, dependencies=gated)
    async def appeal_restriction(body: AppealIn, request: Request, user=Depends(get_current_user)):
        row = await pd.appeal_restriction(db, user, text=body.text)
        await _audit("restriction_appealed", user, request, "provider_directory_appeal", row["id"])
        return row

    @router.get("/directory/providers", dependencies=gated)
    async def search(category: Optional[str] = Query(None, max_length=20),
                     state: Optional[str] = Query(None, max_length=4),
                     limit: int = Query(50, ge=1, le=100), after: Optional[str] = Query(None, max_length=300),
                     user=Depends(get_current_user)):
        return await pd.search(db, category=category, state=state, limit=limit, after=after)

    @router.post("/directory/providers/{listing_id}/reviews", status_code=201, dependencies=reviews_gated)
    async def review(listing_id: str, body: ReviewIn, request: Request, user=Depends(get_current_user)):
        row = await pd.leave_review(db, user, listing_id, rating=body.rating, text=body.text)
        await _audit("review_held", user, request, "provider_listing_review", row["id"], listing_id=listing_id)
        return row

    @router.get("/directory/providers/{listing_id}/reviews", dependencies=reviews_gated)
    async def published(listing_id: str, user=Depends(get_current_user)):
        return {"items": await pd.published_reviews(db, listing_id)}

    @router.get("/directory/reviews/mine", dependencies=reviews_gated)
    async def mine(user=Depends(get_current_user)):
        return {"items": await pd.my_reviews(db, user)}

    @router.post("/directory/reviews/{review_id}/appeal", status_code=201, dependencies=reviews_gated)
    async def appeal_review(review_id: str, body: AppealIn, request: Request, user=Depends(get_current_user)):
        row = await pd.appeal_review(db, user, review_id, text=body.text)
        await _audit("review_appealed", user, request, "provider_directory_appeal", row["id"], review_id=review_id)
        return row

    @router.get("/admin/provider-directory/queue", dependencies=gated)
    async def review_queue(user=Depends(get_current_user)):
        _reviewer(user, step_up=False)
        out = {"items": await pd.queue(db)}
        if pd.reviews_enabled():   # FF-27-R005: held reviews come with the queue while reviews are switched on
            out["held_reviews"] = await pd.held_reviews(db, user)
        out["appeals"] = await pd.waiting_appeals(db, user)   # FF-27-R011: review appeals only while reviews are on
        return out

    @router.post("/admin/provider-directory/versions/{version_id}/decision", dependencies=gated)
    async def decision(version_id: str, body: DecisionIn, request: Request, user=Depends(get_current_user)):
        _reviewer(user, step_up=True)
        row = await pd.decide(db, user, version_id, decision=body.decision, reason=body.reason)
        await _audit(f"version_{row['status']}", user, request, "provider_listing_version", version_id,
                     listing_id=row.get("listing_id"))
        return row

    @router.post("/admin/provider-directory/listings/{listing_id}/restrict", dependencies=gated)
    async def restrict(listing_id: str, body: RestrictIn, request: Request, user=Depends(get_current_user)):
        _reviewer(user, step_up=True)
        row = await pd.restrict(db, user, listing_id, reason=body.reason, notice=body.notice)
        await _audit("restricted", user, request, "provider_listing", listing_id)
        return row

    @router.post("/admin/provider-directory/listings/{listing_id}/lift", dependencies=gated)
    async def lift(listing_id: str, body: LiftIn, request: Request, user=Depends(get_current_user)):
        _reviewer(user, step_up=True)
        row = await pd.lift(db, user, listing_id, reason=body.reason)
        await _audit("restriction_lifted", user, request, "provider_listing", listing_id)
        return row

    @router.get("/admin/provider-directory/listings/{listing_id}/reviews", dependencies=reviews_gated)
    async def held_reviews(listing_id: str, user=Depends(get_current_user)):
        _reviewer(user, step_up=False)
        return {"items": await pd.reviews_for(db, user, listing_id)}

    @router.post("/admin/provider-directory/reviews/{review_id}/decision", dependencies=reviews_gated)
    async def review_decision(review_id: str, body: DecisionIn, request: Request, user=Depends(get_current_user)):
        _reviewer(user, step_up=True)
        row = await pd.decide_review(db, user, review_id, decision=body.decision, reason=body.reason)
        await _audit(f"review_{row['status']}", user, request, "provider_listing_review", review_id,
                     listing_id=row.get("listing_id"))
        return row

    @router.post("/admin/provider-directory/appeals/{appeal_id}/decision", dependencies=gated)
    async def appeal_decision(appeal_id: str, body: AppealDecisionIn, request: Request,
                              user=Depends(get_current_user)):
        _reviewer(user, step_up=True)
        row = await pd.decide_appeal(db, user, appeal_id, outcome=body.outcome, reason=body.reason)
        await _audit(f"appeal_{row['status']}", user, request, "provider_directory_appeal", appeal_id,
                     listing_id=row.get("listing_id"), kind=row.get("kind"))
        return row

    return router

"""Providers Phase 4a and 4b: a provider's recommendations (core/provider_recommendations.py), and the owner side's
and barn management's decisions on them, behind PROVIDER_FEATURES=provider_recommendations (every route is 404 while
it is off)."""
from __future__ import annotations

from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from core import audit
from core import provider_recommendations as pr


class DecisionIn(BaseModel):
    side: str = Field(..., max_length=20)
    decision: str = Field(..., max_length=20)
    explanation: Optional[str] = Field(None, max_length=pr.EXPLANATION_LIMIT)


class OrderIn(BaseModel):
    route: Optional[str] = Field(None, max_length=200)


class RecommendationIn(BaseModel):
    horse_id: str = Field(..., min_length=1, max_length=120)
    kind: str = Field(..., max_length=40)
    text: Optional[str] = Field(None, max_length=pr.TEXT_LIMIT)
    medication: Optional[Dict[str, Any]] = None


def build_router(*, db, get_current_user) -> APIRouter:
    router = APIRouter(tags=["provider-recommendations"])

    def _enabled() -> None:
        if not pr.enabled():
            raise HTTPException(404, "Not found")

    gated = [Depends(_enabled)]

    async def _audit(action, user, request, row) -> None:
        stored = await db[pr.COLLECTION].find_one({"id": row["id"]}, {"_id": 0, "barn_id": 1}) or {}   # the horse's barn
        await audit.record(action=f"provider.recommendation.{action}", user=user, request=request,
                           barn_id=stored.get("barn_id"), resource_type="provider_recommendation", resource_id=row["id"],
                           metadata={"horse_id": row.get("horse_id"), "kind": row.get("kind")})

    @router.post("/service-provider/recommendations", status_code=201, dependencies=gated)
    async def create(body: RecommendationIn, request: Request, user=Depends(get_current_user)):
        made = await pr.create(db, user, body.model_dump())
        await _audit("created", user, request, made)
        await pr.tell_created(db, made["id"])
        return made

    @router.get("/service-provider/recommendations", dependencies=gated)
    async def mine(user=Depends(get_current_user)):
        return {"items": await pr.mine(db, user), "kinds": [{"value": k, "label": pr.KIND_LABELS[k],
                                                             "barn_decides": k in pr.BARN_WORK} for k in pr.KINDS]}

    @router.post("/service-provider/recommendations/{recommendation_id}/withdraw", dependencies=gated)
    async def withdraw(recommendation_id: str, request: Request, user=Depends(get_current_user)):
        row = await pr.withdraw(db, user, recommendation_id)
        await _audit("withdrawn", user, request, row)
        return row

    @router.get("/horses/{horse_id}/provider-recommendations", dependencies=gated)
    async def for_horse(horse_id: str, side: str, user=Depends(get_current_user)):
        """4b: the owner side's (side=owner) or barn management's (side=management) recommendations on a horse."""
        return {"items": await pr.for_horse(db, user, horse_id, side), "side": side}

    @router.post("/provider-recommendations/{recommendation_id}/decide", dependencies=gated)
    async def decide(recommendation_id: str, body: DecisionIn, request: Request, user=Depends(get_current_user)):
        row = await pr.decide(db, user, recommendation_id, body.side, body.decision, body.explanation)
        await audit.record(action="provider.recommendation.decided", user=user, request=request,
                           barn_id=(row.get("_horse") or {}).get("barn_id") or row.get("barn_id"),
                           resource_type="provider_recommendation", resource_id=row["id"],
                           metadata={"horse_id": row.get("horse_id"), "kind": row.get("kind"), "side": body.side,
                                     "decision": body.decision, "status": row.get("status")})
        await pr.tell_decided(db, row, body.side, user, body.decision)
        return pr.decider_view(row, body.side, user.get("id"), row.get("_horse"))

    @router.post("/provider-recommendations/{recommendation_id}/order", dependencies=gated)
    async def create_order(recommendation_id: str, request: Request, body: Optional[OrderIn] = None,
                           user=Depends(get_current_user)):
        """4c: management turns an accepted medication recommendation into Care's medication order."""
        made = await pr.create_order(db, user, recommendation_id, route=(body.route if body else None))
        row, horse = made["recommendation"], made["horse"]
        await audit.record(action="provider.recommendation.ordered", user=user, request=request, barn_id=horse.get("barn_id"),
                           resource_type="provider_recommendation", resource_id=row["id"],
                           metadata={"horse_id": row.get("horse_id"), "medication_id": (made["order"] or {}).get("id")})
        await pr.tell_ordered(db, row, horse)
        # Only the order's id: Care's row carries the provider's account id in its source, which a decider never reads.
        return {"recommendation": pr.decider_view(row, pr.MANAGEMENT_SIDE, user.get("id"), horse),
                "order": {"id": (made["order"] or {}).get("id")}}

    return router

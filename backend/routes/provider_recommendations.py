"""Providers Phase 4a: a provider's recommendations (core/provider_recommendations.py), behind
PROVIDER_FEATURES=provider_recommendations (every route is 404 while it is off)."""
from __future__ import annotations

from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from core import audit
from core import provider_recommendations as pr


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

    return router

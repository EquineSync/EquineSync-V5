"""GET /ai/lanes: eligible AI lanes with their actual state (FF-38-R001).

Dormant unless ``AI_FEATURES`` names ``lane_registry``; then the AI page
shows only these lanes. With the switch off the route answers 404 and the
page keeps its existing static presentation.
"""
from fastapi import APIRouter, Depends, HTTPException, Response

from core import ai_features
from core.ai_lanes import availability


def build_router(*, db, get_current_user, provider_configured, model, load_usage):
    router = APIRouter(prefix="/ai/lanes", tags=["ai-lanes"])

    @router.get("")
    async def lanes(response: Response, user=Depends(get_current_user)):
        if not ai_features.enabled(ai_features.LANE_REGISTRY):
            raise HTTPException(404, "Not found")
        response.headers["Cache-Control"] = "no-store, private"
        return await availability(db, user, provider_configured=provider_configured,
                                  model=model, usage=await load_usage(user))

    return router

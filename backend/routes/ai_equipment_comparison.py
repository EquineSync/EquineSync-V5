"""Optional AI equipment comparison (FF-25-R007). See core/ai_equipment_comparison.py."""
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request, Response

from core.ai_equipment_comparison import PRIVATE, Comparisons, Prepare, context, current_comparison_actor, enabled, fail


def build_router(*, db, get_current_user, create_job, configured):
    async def private(response: Response):
        response.headers.update(PRIVATE)
    router = APIRouter(prefix="/ai/equipment-comparison", tags=["equipment-comparison"], dependencies=[Depends(private)])
    service = Comparisons(db, create_job)

    @router.get("/capabilities")
    async def capabilities(horse_id: Optional[str] = None, user=Depends(get_current_user)):
        on = enabled()
        may = False
        if on and horse_id:
            try:
                await current_comparison_actor(db, user, horse_id)
                may = True
            except HTTPException:
                may = False
        return {"enabled": on, "configured": bool(on and configured), "may_compare": may,
                "effect": "private_review_only" if on else None}

    @router.get("/context")
    async def sources(horse_id: str, user=Depends(get_current_user)):
        return {**await context(db, user, horse_id), "configured": configured, "effect": "private_review_only"}

    @router.get("/jobs")
    async def recent(horse_id: str, user=Depends(get_current_user)):
        return await service.recent(user, horse_id)

    @router.post("/prepare", status_code=201)
    async def prepare(body: Prepare, request: Request, user=Depends(get_current_user)):
        if not enabled():
            fail("Equipment comparison is not available.", 404)
        if not configured:
            fail("AI drafting is not configured. Setups and the equipment list remain available.", 503)
        return await service.prepare(user, body, request)

    @router.get("/create-receipts/{request_id}")
    async def receipt(request_id: str, user=Depends(get_current_user)):
        return await service.receipt(user, request_id)

    @router.get("/jobs/{job_id}")
    async def read(job_id: str, user=Depends(get_current_user)):
        return await service.read(user, job_id)

    return router

"""Optional AI shift briefing (FF-22-R006). See core/ai_shift_briefings.py."""
from fastapi import APIRouter, Depends, Request, Response

from core.ai_shift_briefings import PRIVATE, Briefings, Prepare, context, enabled, fail


def build_router(*, db, get_current_user, create_job, configured):
    async def private(response: Response):
        response.headers.update(PRIVATE)
    router = APIRouter(prefix="/ai/shift-briefings", tags=["shift-briefings"], dependencies=[Depends(private)])
    service = Briefings(db, create_job)

    @router.get("/context")
    async def sources(user=Depends(get_current_user)):
        return {**await context(db, user), "configured": configured, "effect": "private_review_only"}

    @router.get("/jobs")
    async def recent(user=Depends(get_current_user)):
        return await service.recent(user)

    @router.post("/prepare", status_code=201)
    async def prepare(body: Prepare, request: Request, user=Depends(get_current_user)):
        if not enabled():
            fail("Shift briefings are not available.", 404)
        if not configured:
            fail("AI drafting is not configured. The handoff reports remain available.", 503)
        return await service.prepare(user, body, request)

    @router.get("/create-receipts/{request_id}")
    async def receipt(request_id: str, user=Depends(get_current_user)):
        return await service.receipt(user, request_id)

    @router.get("/jobs/{job_id}")
    async def read(job_id: str, user=Depends(get_current_user)):
        return await service.read(user, job_id)

    return router

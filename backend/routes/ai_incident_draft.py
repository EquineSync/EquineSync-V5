"""Incident report draft from a description (FF-38-R011, B3). See core/ai_incident_draft.py."""
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request, Response

from core.ai_incident_draft import PRIVATE, Drafts, Prepare, current_incident_actor, enabled, fail


def build_router(*, db, get_current_user, create_job, configured):
    async def private(response: Response):
        response.headers.update(PRIVATE)
    router = APIRouter(prefix="/ai/incident-draft", tags=["incident-draft"], dependencies=[Depends(private)])
    service = Drafts(db, create_job)

    @router.get("/capabilities")
    async def capabilities(horse_id: Optional[str] = None, user=Depends(get_current_user)):
        on = enabled()
        may = False
        if on:
            try:
                await current_incident_actor(db, user, horse_id or None)
                may = True
            except HTTPException:
                may = False
        return {"enabled": on, "configured": bool(on and configured), "may_draft": may,
                "effect": "form_prefill_only" if on else None}

    @router.post("/prepare", status_code=201)
    async def prepare(body: Prepare, request: Request, user=Depends(get_current_user)):
        if not enabled():
            fail("Incident drafts are not available.", 404)
        if not configured:
            fail("AI drafting is not configured. Fill in the incident form by hand.", 503)
        return await service.prepare(user, body, request)

    @router.get("/create-receipts/{request_id}")
    async def receipt(request_id: str, user=Depends(get_current_user)):
        return await service.receipt(user, request_id)

    @router.get("/jobs/{job_id}")
    async def read(job_id: str, user=Depends(get_current_user)):
        return await service.read(user, job_id)

    return router

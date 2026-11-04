"""Cited summaries for the approved AI packages (FF-38-R011). See core/ai_cited_summaries.py."""
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response

from core.ai_cited_summaries import PRIVATE, Prepare, Summaries, context, current_summary_actor, fail, spec_for


def build_router(*, db, get_current_user, create_job, configured):
    async def private(response: Response):
        response.headers.update(PRIVATE)

    async def switched_on(kind: str):
        # Before any body is read: with the switch off every route is a 404,
        # never a validation error that shows the route exists.
        from core import ai_features
        if not ai_features.enabled(spec_for(kind).feature):
            fail("This summary is not available.", 404)
    router = APIRouter(prefix="/ai/summaries", tags=["ai-summaries"], dependencies=[Depends(private), Depends(switched_on)])
    service = Summaries(db, create_job)

    @router.get("/{kind}/offered")
    async def offered(kind: str, user=Depends(get_current_user)):
        """Whether this reader may ask for this kind here: one cheap check for a page."""
        spec, _actor = await current_summary_actor(db, user, kind)
        return {"offered": True, "kind": kind, "label": spec.label, "configured": configured}

    @router.get("/{kind}/context")
    async def sources(kind: str, subject: Optional[str] = None, selected: Optional[List[str]] = Query(default=None, max_length=30),
                      user=Depends(get_current_user)):
        return {**await context(db, user, kind, subject, selected), "configured": configured, "effect": "private_review_only"}

    @router.get("/{kind}/jobs")
    async def recent(kind: str, subject: Optional[str] = None, user=Depends(get_current_user)):
        return await service.recent(user, kind, subject)

    @router.post("/{kind}/prepare", status_code=201)
    async def prepare(kind: str, request: Request, user=Depends(get_current_user)):
        # The body is read only after the switch and reader checks, so with the
        # switch off even an unreadable body is a 404.
        await current_summary_actor(db, user, kind)
        try:
            body = Prepare.model_validate(await request.json())
        except ValueError as error:  # JSON decode errors and pydantic ValidationError
            raise HTTPException(422, "A request id and the current source version are required.") from error
        if not configured:
            fail("AI drafting is not configured. The records remain available.", 503)
        return await service.prepare(user, kind, body, request)

    @router.get("/{kind}/create-receipts/{request_id}")
    async def receipt(kind: str, request_id: str, user=Depends(get_current_user)):
        return await service.receipt(user, kind, request_id)

    @router.get("/{kind}/jobs/{job_id}")
    async def read(kind: str, job_id: str, user=Depends(get_current_user)):
        return await service.read(user, kind, job_id)

    return router

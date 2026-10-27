"""Agreement explanation (FF-30-R012): a cited review aid, not legal advice.

See core/agreement_explanations.py. Every route is private and 404 while
``AI_FEATURES=agreement_explanation`` is off.
"""
from fastapi import APIRouter, Depends, Request, Response

from core.agreement_explanations import LABEL, PRIVATE, Explanations, Prepare, enabled, fail


def build_router(*, db, get_current_user, create_job, configured):
    async def private(response: Response):
        response.headers.update(PRIVATE)
    router = APIRouter(prefix="/ai/agreement-explanations", tags=["agreement-explanations"], dependencies=[Depends(private)])
    service = Explanations(db, create_job)

    @router.post("/prepare", status_code=201)
    async def prepare(body: Prepare, request: Request, user=Depends(get_current_user)):
        if not enabled():
            fail("Agreement explanations are not available.", 404)
        if not configured:
            fail(f"AI explanation is not configured here. Read the stored agreement text itself. ({LABEL}.)", 503)
        return await service.prepare(user, body, request)

    @router.get("/create-receipts/{request_id}")
    async def receipt(request_id: str, user=Depends(get_current_user)):
        return await service.receipt(user, request_id)

    @router.get("/jobs/{job_id}")
    async def read(job_id: str, user=Depends(get_current_user)):
        return await service.read(user, job_id)

    return router

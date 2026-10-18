"""Scheduling-owned review endpoints, registered by the operations router."""
from fastapi import APIRouter, Depends, Response
from core.schedule_change_proposals import Proposals, Selection, Confirm, PRIVATE


def build_router(*, db, get_current_user, domain_context):
    async def private(response: Response): response.headers.update(PRIVATE)
    router = APIRouter(prefix='/lesson-change-proposals', tags=['scheduling'], dependencies=[Depends(private)])
    service = Proposals(db, domain_context)

    @router.get('/sources')
    async def sources(user=Depends(get_current_user)): return await service.sources(user)

    @router.get('')
    async def recent(user=Depends(get_current_user)): return await service.recent(user)

    @router.post('/context')
    async def context(body: Selection, user=Depends(get_current_user)): return await service.context(user, body)

    @router.post('/confirm', status_code=201)
    async def confirm(body: Confirm, user=Depends(get_current_user)): return await service.confirm(user, body)

    @router.get('/receipts/{request_id}')
    async def receipt(request_id: str, user=Depends(get_current_user)): return await service.receipt(user, request_id)

    return router

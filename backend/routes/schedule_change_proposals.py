"""Scheduling-owned review endpoints, registered by the operations router."""
from fastapi import APIRouter, Depends, Request, Response
from core.schedule_change_proposals import Apply, Proposals, Selection, Confirm, PRIVATE


def build_router(*, db, get_current_user, domain_context, apply_move=None):
    async def private(response: Response): response.headers.update(PRIVATE)
    router = APIRouter(prefix='/lesson-change-proposals', tags=['scheduling'], dependencies=[Depends(private)])
    service = Proposals(db, domain_context, apply_move)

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

    # FF-38-R007 (T4): the lesson's own trainer applies a held proposal; 404 while the switch is off.
    @router.get('/{proposal_id}/apply')
    async def apply_view(proposal_id: str, user=Depends(get_current_user)): return await service.apply_view(user, proposal_id)

    @router.get('/{proposal_id}/options')
    async def options(proposal_id: str, user=Depends(get_current_user)): return await service.options(user, proposal_id)

    @router.post('/{proposal_id}/apply')
    async def apply(proposal_id: str, body: Apply, request: Request, user=Depends(get_current_user)):
        return await service.apply(user, proposal_id, body, request)

    return router

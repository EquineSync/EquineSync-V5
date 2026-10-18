"""Private source-bound proposals within the existing horse Care authority."""
from fastapi import APIRouter, Depends, Request, Response
from core.ai_care_checklists import Checklists, Prepare, Review, context, current_care_actor, fail, PRIVATE
from core.tenancy import resolve_barn_id


def build_router(*, db, get_current_user, create_job, configured):
    async def private(response: Response):
        response.headers.update(PRIVATE)
    router = APIRouter(prefix='/ai/care-checklists/{horse_id}', tags=['care-checklists'], dependencies=[Depends(private)])
    service = Checklists(db, create_job)

    @router.get('/context')
    async def sources(horse_id: str, user=Depends(get_current_user)):
        return {**await context(db, user, horse_id), 'configured': configured,
            'effect': 'private_review_only'}

    @router.get('/photos')
    async def photos(horse_id: str, user=Depends(get_current_user)):
        from routes.ai_assistant import _output_version
        actor = await current_care_actor(db, user, horse_id)
        rows = await db.ai_draft_jobs.find({'user_id': actor['id'], 'barn_id': resolve_barn_id(actor),
            'source_type': 'care_evidence', 'deleted_at': None,
            'status': {'$in': ['draft_ready', 'draft_needs_manual_review']}}, {'_id': 0}).sort('created_at', -1).limit(50).to_list(50)
        result = []
        for row in rows:
            source = await db.ai_draft_sources.find_one({'id': row.get('source_id'), 'user_id': actor['id'],
                'barn_id': resolve_barn_id(actor), 'status': 'uploaded', 'deleted_at': None}, {'_id': 0})
            if source and str(source.get('mime_type', '')).startswith('image/'):
                result.append({'id': row['id'], 'output_version': _output_version(row), 'created_at': row.get('created_at'),
                    'label': 'Private care photo extraction'})
        await current_care_actor(db, user, horse_id)
        return {'photos': result}

    @router.get('/jobs')
    async def recent(horse_id: str, user=Depends(get_current_user)):
        actor = await current_care_actor(db, user, horse_id)
        rows = await db.ai_draft_jobs.find({'user_id': actor['id'], 'barn_id': resolve_barn_id(actor),
            'source_type': 'care_checklist', 'care_checklist_context.horse_id': horse_id, 'deleted_at': None},
            {'_id': 0, 'id': 1, 'created_at': 1, 'status': 1, 'review_status': 1}).sort('created_at', -1).limit(50).to_list(50)
        await current_care_actor(db, user, horse_id)
        return {'jobs': rows}

    @router.post('/prepare', status_code=201)
    async def prepare(horse_id: str, body: Prepare, request: Request, user=Depends(get_current_user)):
        if not configured:
            fail('AI extraction is not configured. Your ordinary Care workspace remains available.', 503)
        return await service.prepare(user, horse_id, body, request)

    @router.get('/create-receipts/{request_id}')
    async def receipt(horse_id: str, request_id: str, user=Depends(get_current_user)):
        return await service.receipt(user, horse_id, request_id)

    @router.get('/jobs/{job_id}')
    async def read(horse_id: str, job_id: str, user=Depends(get_current_user)):
        return await service.read(user, horse_id, job_id)

    @router.post('/jobs/{job_id}/review')
    async def review(horse_id: str, job_id: str, body: Review, user=Depends(get_current_user)):
        return await service.review(user, horse_id, job_id, body)

    @router.get('/jobs/{job_id}/reviews/{request_id}')
    async def review_receipt(horse_id: str, job_id: str, request_id: str, user=Depends(get_current_user)):
        return await service.review_receipt(user, horse_id, job_id, request_id)

    return router

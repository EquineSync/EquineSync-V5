"""Read-only participant/guardian lesson workspace; no staff editing authority."""
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from core import training_features
from core.own_lessons import workspace
from core.lesson_preparation import preparation


def build_router(*, db, get_current_user):
    router = APIRouter()

    @router.get('/my-lessons')
    async def own_lessons(response: Response, user=Depends(get_current_user)):
        response.headers['Cache-Control'] = 'no-store'
        response.headers['Vary'] = 'Authorization, X-Active-Barn'
        # Whether this environment offers Find a lesson time and lesson requests, so the page never shows a dead end.
        return {**await workspace(db, user), 'lesson_requests_available': training_features.enabled(training_features.LESSONS)}

    @router.get('/my-lessons/{lesson_id}/preparation')
    async def lesson_preparation(lesson_id: str, request: Request, response: Response, user=Depends(get_current_user)):
        headers = {'Cache-Control': 'private, no-store', 'Vary': 'Authorization, X-Active-Barn'}
        try:
            if request.query_params:
                raise HTTPException(422, 'Lesson preparation does not accept additional data requests')
            result = await preparation(db, user, lesson_id)
        except HTTPException as exc:
            exc.headers = {**(exc.headers or {}), **headers}
            raise
        response.headers.update(headers)
        return result

    return router

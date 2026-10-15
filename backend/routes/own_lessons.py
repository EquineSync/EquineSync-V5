"""Read-only participant/guardian lesson workspace; no staff editing authority."""
from fastapi import APIRouter, Depends, Response
from core.own_lessons import workspace


def build_router(*, db, get_current_user):
    router = APIRouter()

    @router.get('/my-lessons')
    async def own_lessons(response: Response, user=Depends(get_current_user)):
        response.headers['Cache-Control'] = 'no-store'
        response.headers['Vary'] = 'Authorization, X-Active-Barn'
        return await workspace(db, user)

    return router

"""Read/review only financial import workspace; no payment mutation routes."""
from fastapi import APIRouter, Depends, Path, Response
from core import financial_import_observations as observations


def build_router(*, db, get_current_user):
    async def private(response: Response):
        response.headers['Cache-Control'] = 'private, no-store'
        response.headers['Vary'] = 'Authorization, X-Active-Barn'
    router = APIRouter(prefix='/billing/import-observations', dependencies=[Depends(private)])

    @router.get('')
    async def list_own(user=Depends(get_current_user)):
        return await observations.list_observations(db, user)

    @router.post('')
    async def keep(body: observations.Keep, user=Depends(get_current_user)):
        return await observations.keep(db, user, body)

    @router.get('/receipt/{job_id}/{output_version}')
    async def receipt(job_id: str = Path(min_length=1, max_length=128),
                      output_version: str = Path(pattern=r'^[a-f0-9]{64}$'), user=Depends(get_current_user)):
        return await observations.receipt(db, user, job_id, output_version)

    return router

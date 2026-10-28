"""Apple Watch glance and acknowledgement (FF-48-R004). See core/watch_glance.py.

Every route answers 404 unless ``AI_FEATURES`` names ``watch``.
"""
from fastapi import APIRouter, Depends, Response

from core import watch_glance


def build_router(*, db, get_current_user):
    async def private(response: Response):
        response.headers["Cache-Control"] = "private, no-store"
    router = APIRouter(prefix="/watch", tags=["watch"], dependencies=[Depends(private)])

    @router.get("/glance")
    async def glance(user=Depends(get_current_user)):
        return await watch_glance.glance(db, user)

    @router.post("/acknowledgements", status_code=201)
    async def acknowledge(body: watch_glance.AckIn, user=Depends(get_current_user)):
        return await watch_glance.acknowledge(db, user, body)

    return router

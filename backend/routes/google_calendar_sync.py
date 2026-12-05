"""Authenticated Calendar OAuth. Only the initiating trainer can complete or disconnect a consent."""
from fastapi import APIRouter, Depends, Header, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field

from core import google_calendar_sync as sync


class Completion(BaseModel):
    model_config = ConfigDict(extra="forbid")
    state: str = Field(min_length=16, max_length=256)
    code: str = Field(min_length=1, max_length=2048)


def build_router(*, db, get_current_user):
    def private(response: Response):
        response.headers["Cache-Control"] = "no-store"

    router = APIRouter(prefix="/calendar-sync/google", tags=["google-calendar-sync"], dependencies=[Depends(private)])

    @router.get("/connection")
    async def status(user=Depends(get_current_user)):
        return await sync.read(db, user)

    @router.post("/connect/start")
    async def start(user=Depends(get_current_user)):
        return await sync.start(db, user)

    @router.post("/connect/complete")
    async def complete(body: Completion, user=Depends(get_current_user)):
        return await sync.complete(db, user, body.code, body.state)

    @router.delete("/connection")
    async def disconnect(if_match: str = Header(default=""), user=Depends(get_current_user)):
        if not if_match or len(if_match) > 80:
            raise HTTPException(409, "Check the current Calendar connection before disconnecting.")
        return await sync.disconnect(db, user, if_match.strip('"'))

    return router

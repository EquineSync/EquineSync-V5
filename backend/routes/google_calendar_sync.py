"""Authenticated Calendar OAuth. Only the initiating trainer can complete or disconnect a consent."""
from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from core import google_calendar_sync as sync


class Completion(BaseModel):
    model_config = ConfigDict(extra="forbid")
    state: str = Field(min_length=16, max_length=256)
    code: str = Field(min_length=1, max_length=2048)


def build_router(*, db, get_current_user, require_active_facility):
    def private(response: Response):
        response.headers["Cache-Control"] = "no-store"

    router = APIRouter(prefix="/calendar-sync/google", tags=["google-calendar-sync"], dependencies=[Depends(private)])

    @router.get("/connection")
    async def status(request: Request, user=Depends(get_current_user)):
        # Free period slice 1b: with FINANCE_FEATURES=free_period, the read-only check is asked after the gate, so it
        # reuses the gate's answer for this request instead of reading the payment gate a second time. With the switch
        # off, as before.
        from core import finance_features
        from core.tenancy import read_only_for
        after_the_gate = finance_features.enabled(finance_features.FREE_PERIOD)
        view = await sync.read(db, user, read_only_check=not after_the_gate)
        if view["available"]:
            try:
                await require_active_facility(user=user, request=request)
            except HTTPException as refusal:
                if refusal.status_code not in (402, 403):
                    raise
                view["available"] = False
        if after_the_gate and view["available"] and await read_only_for(db, user):
            view["available"] = False
        return view

    @router.post("/connect/start")
    async def start(user=Depends(require_active_facility)):
        return await sync.start(db, user)

    @router.post("/connect/complete")
    async def complete(body: Completion, request: Request, user=Depends(require_active_facility)):
        async def recheck_facility():
            await require_active_facility(user=user, request=request)
        return await sync.complete(db, user, body.code, body.state, recheck_facility=recheck_facility)

    @router.delete("/connection")
    async def disconnect(if_match: str = Header(default=""), x_calendar_acknowledgement: str | None = Header(default=None),
                         user=Depends(get_current_user)):
        if not if_match or len(if_match) > 80:
            raise HTTPException(409, "Check the current Calendar connection before disconnecting.")
        return await sync.disconnect(db, user, if_match.strip('"'), acknowledgement=x_calendar_acknowledgement)

    return router

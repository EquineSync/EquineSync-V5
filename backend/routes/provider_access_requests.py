"""Providers 5b: a provider asks the owner side for more time on their ledger access (core/provider_access_requests.py),
behind PROVIDER_FEATURES=provider_access_requests with grant_extension (every route is 404 while either is off).
Approving is the owner's extension (routes/horse_ledger_grants.py and the access_ledger editor command), which answers
the request; only declining has a route here."""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from core import audit
from core import provider_access_requests as par


class AskIn(BaseModel):
    grant_id: str = Field(..., min_length=1, max_length=120)
    ends_at: str = Field(..., min_length=1, max_length=64)
    note: Optional[str] = Field(None, max_length=par.NOTE_LIMIT)


class DeclineIn(BaseModel):
    explanation: Optional[str] = Field(None, max_length=par.EXPLANATION_LIMIT)


def build_router(*, db, get_current_user) -> APIRouter:
    router = APIRouter(tags=["provider-access-requests"])

    def _enabled() -> None:
        if not par.enabled():
            raise HTTPException(404, "Not found")

    gated = [Depends(_enabled)]

    async def _audit(action, user, request, row) -> None:
        await audit.record(action=f"provider.access_request.{action}", user=user, request=request,
                           barn_id=row.get("barn_id"), resource_type="provider_access_request", resource_id=row["id"],
                           metadata={"horse_id": row.get("horse_id"), "grant_id": row.get("grant_id"),
                                     "ends_at": row.get("ends_at")})

    async def _stored(request_id: str):
        return await db[par.COLLECTION].find_one({"id": request_id}, {"_id": 0}) or {}

    @router.get("/service-provider/access-requests", dependencies=gated)
    async def mine(user=Depends(get_current_user)):
        return {"items": await par.mine(db, user)}

    @router.post("/service-provider/access-requests", status_code=201, dependencies=gated)
    async def ask(body: AskIn, request: Request, user=Depends(get_current_user)):
        made = await par.ask(db, user, grant_id=body.grant_id, ends_at=body.ends_at, note=body.note)
        stored = await _stored(made["id"])
        await _audit("created", user, request, stored)
        await par.tell_asked(db, stored, user)
        return made

    @router.post("/service-provider/access-requests/{request_id}/withdraw", dependencies=gated)
    async def withdraw(request_id: str, request: Request, user=Depends(get_current_user)):
        done = await par.withdraw(db, user, request_id)
        await _audit("withdrawn", user, request, await _stored(request_id))
        return done

    @router.get("/horses/{horse_id}/access-requests", dependencies=gated)
    async def for_horse(horse_id: str, user=Depends(get_current_user)):
        return {"items": await par.for_horse(db, user, horse_id)}

    @router.post("/access-requests/{request_id}/decline", dependencies=gated)
    async def decline(request_id: str, body: DeclineIn, request: Request, user=Depends(get_current_user)):
        row = await par.decline(db, user, request_id, body.explanation)
        await _audit("declined", user, request, row)
        await par.tell_declined(db, row)
        return {"id": row["id"], "status": row["status"]}

    return router

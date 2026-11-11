"""Broadcast audience review and saved audiences (FF-28-R004, FF-28-R005).

Dormant: every route answers 404 unless ``COMMS_FEATURES`` names
``broadcasts``. Nothing here sends; see core/broadcast_audiences.py.
"""
from __future__ import annotations

from typing import Any, Dict

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field

from core import broadcast_audiences as audiences
from core import comms_features


class ReviewIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    criteria: Dict[str, Any]


class SaveIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(max_length=audiences.MAX_NAME)
    criteria: Dict[str, Any]
    review_token: str = Field(min_length=64, max_length=64)


class ConfirmIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    review_token: str = Field(min_length=64, max_length=64)


def build_router(db, get_current_user) -> APIRouter:
    router = APIRouter()

    async def sender(user) -> str:
        if not comms_features.enabled(comms_features.BROADCASTS):
            raise HTTPException(404, "Not found")
        return await audiences.require_sender(db, user)

    def private(response: Response) -> None:
        # Recipient names are for the sender only.
        response.headers["Cache-Control"] = "no-store, private"

    @router.get("/broadcasts/people")
    async def people(response: Response, user=Depends(get_current_user)):
        barn_id = await sender(user)
        private(response)
        return await audiences.people(db, user, barn_id)

    @router.post("/broadcasts/audience-review")
    async def review_audience(body: ReviewIn, response: Response, user=Depends(get_current_user)):
        barn_id = await sender(user)
        private(response)
        return await audiences.compute(db, user, barn_id, body.criteria)

    @router.get("/broadcast-audiences")
    async def list_audiences(response: Response, user=Depends(get_current_user)):
        barn_id = await sender(user)
        private(response)
        return {"audiences": await audiences.list_own(db, user, barn_id)}

    @router.post("/broadcast-audiences")
    async def save_audience(body: SaveIn, response: Response, user=Depends(get_current_user)):
        barn_id = await sender(user)
        private(response)
        return await audiences.save(db, user, barn_id, name=body.name, criteria=body.criteria,
                                    reviewed_token=body.review_token)

    @router.get("/broadcast-audiences/{audience_id}/review")
    async def review_saved(audience_id: str, response: Response, user=Depends(get_current_user)):
        barn_id = await sender(user)
        private(response)
        return await audiences.review(db, user, barn_id, audience_id)

    @router.post("/broadcast-audiences/{audience_id}/confirm-review")
    async def confirm_saved(audience_id: str, body: ConfirmIn, response: Response, user=Depends(get_current_user)):
        barn_id = await sender(user)
        private(response)
        return await audiences.confirm_review(db, user, barn_id, audience_id, body.review_token)

    @router.post("/broadcast-audiences/{audience_id}/archive")
    async def archive_saved(audience_id: str, user=Depends(get_current_user)):
        barn_id = await sender(user)
        return await audiences.archive(db, user, barn_id, audience_id)

    return router

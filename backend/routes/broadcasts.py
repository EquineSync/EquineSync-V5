"""Broadcast send, received copies, private reply threads and handlers
(FF-28-R004 to R007). Dormant: every route answers 404 unless
``COMMS_FEATURES`` names ``broadcasts``. See core/broadcasts.py.
"""
from __future__ import annotations

from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field

from core import broadcast_audiences as audiences
from core import broadcasts
from core import comms_features
from core.communication_commands import require_active
from core.tenancy import resolve_barn_id

REQUEST_ID = r"^[A-Za-z0-9_-]{6,128}$"


class SendIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    subject: str = Field(max_length=broadcasts.MAX_SUBJECT)
    body: str = Field(max_length=broadcasts.MAX_BODY)
    criteria: Dict[str, Any]
    review_token: str = Field(min_length=64, max_length=64)
    request_id: str = Field(pattern=REQUEST_ID)


class ReplyIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    body: str = Field(max_length=broadcasts.MAX_BODY)
    request_id: str = Field(pattern=REQUEST_ID)


class HandlerIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    user_id: str = Field(min_length=1, max_length=128)
    action: str = Field(pattern=r"^(add|remove)$")
    reason: str = Field(max_length=300)


def build_router(db, get_current_user) -> APIRouter:
    router = APIRouter()

    def gate(response: Optional[Response] = None) -> None:
        if not comms_features.enabled(comms_features.BROADCASTS):
            raise HTTPException(404, "Not found")
        if response is not None:
            response.headers["Cache-Control"] = "no-store, private"

    @router.post("/broadcasts")
    async def send_broadcast(body: SendIn, response: Response, user=Depends(get_current_user)):
        gate(response)
        barn_id = await audiences.require_sender(db, user)
        return await broadcasts.send(db, user, barn_id, subject=body.subject, body=body.body, criteria=body.criteria,
                                     reviewed_token=body.review_token, request_id=body.request_id)

    @router.get("/broadcasts/sent")
    async def sent_broadcasts(response: Response, user=Depends(get_current_user)):
        gate(response)
        return {"broadcasts": await broadcasts.handled(db, user, resolve_barn_id(user))}

    @router.get("/broadcasts/received")
    async def received_broadcasts(response: Response, user=Depends(get_current_user)):
        gate(response)
        require_active(user)
        return {"broadcasts": await broadcasts.received(db, user)}

    @router.get("/broadcasts/received/{broadcast_id}")
    async def received_broadcast(broadcast_id: str, response: Response, user=Depends(get_current_user)):
        gate(response)
        require_active(user)
        return await broadcasts.received_one(db, user, broadcast_id)

    @router.post("/broadcasts/received/{broadcast_id}/replies")
    async def reply_to_broadcast(broadcast_id: str, body: ReplyIn, response: Response, user=Depends(get_current_user)):
        gate(response)
        return await broadcasts.reply_as_recipient(db, user, broadcast_id, body=body.body, request_id=body.request_id)

    @router.post("/broadcasts/{broadcast_id}/handlers")
    async def change_handler(broadcast_id: str, body: HandlerIn, response: Response, user=Depends(get_current_user)):
        gate(response)
        return await broadcasts.change_handler(db, user, resolve_barn_id(user), broadcast_id,
                                               target_user_id=body.user_id, action=body.action, reason=body.reason)

    @router.get("/broadcast-threads")
    async def list_threads(response: Response, broadcast_id: Optional[str] = None, user=Depends(get_current_user)):
        gate(response)
        require_active(user)
        return {"threads": await broadcasts.threads_for(db, user, broadcast_id)}

    @router.get("/broadcast-threads/{thread_id}")
    async def get_thread(thread_id: str, response: Response, user=Depends(get_current_user)):
        gate(response)
        require_active(user)
        return await broadcasts.thread_detail(db, user, thread_id)

    @router.post("/broadcast-threads/{thread_id}/messages")
    async def post_in_thread(thread_id: str, body: ReplyIn, response: Response, user=Depends(get_current_user)):
        gate(response)
        return await broadcasts.reply_in_thread(db, user, thread_id, body=body.body, request_id=body.request_id)

    return router

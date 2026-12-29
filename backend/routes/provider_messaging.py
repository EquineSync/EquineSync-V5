"""routes/provider_messaging.py — Service Provider Premium messaging (core/provider_messaging.py; G1 A8).

    GET  /service-provider/messages                  the provider's own threads (by id, never by barn)
    GET  /service-provider/messages/recipients       who the provider may write to about a granted horse
    POST /service-provider/messages                  send, grant- and ID-scoped, through the shared safeguarding path

Every route is gated by the Premium capability ``messaging`` (403
``premium_required`` otherwise) and audited. Barn users reply through the
ordinary POST /messages with the provider's id.
"""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from core import audit
from core import provider_messaging as pm
from core.provider_access import is_provider_user
from core.provider_entitlements import require_provider_capability


class SendIn(BaseModel):
    horse_id: str = Field(..., min_length=1, max_length=120)
    to_user_id: str = Field(..., min_length=1, max_length=120)
    subject: str = Field(..., min_length=1, max_length=160)
    body: str = Field(..., min_length=1, max_length=4000)
    # FF-27 D5 (switched): a directory listing to share, accepted only on the keyed editor send.
    shared_listing_id: Optional[str] = Field(None, max_length=64)


def build_router(*, db, get_current_user, new_id) -> APIRouter:
    router = APIRouter(tags=["provider-messaging"])

    async def _gate(user, request: Request, resource_id: Optional[str] = None):
        if not is_provider_user(user):
            raise HTTPException(403, "Service provider account required")
        await require_provider_capability(db, user, pm.CAPABILITY, request=request,
                                          resource_type="provider_message", resource_id=resource_id)

    @router.get("/service-provider/messages")
    async def list_messages(request: Request, horse_id: Optional[str] = None, user=Depends(get_current_user)):
        await _gate(user, request)
        return {"items": await pm.list_provider_messages(db, user, horse_id=horse_id),
                "delivery": "in_app_logged; email and SMS only when the founder enables that channel"}

    @router.get("/service-provider/messages/recipients")
    async def recipients(request: Request, horse_id: str, user=Depends(get_current_user)):
        await _gate(user, request, resource_id=horse_id)
        scope = await pm.recipients_for_horse(db, user, horse_id)
        return {"horse": scope["horse"], "recipients": scope["recipients"]}

    @router.post("/service-provider/messages", status_code=201)
    async def send(body: SendIn, request: Request, user=Depends(get_current_user)):
        await _gate(user, request, resource_id=body.horse_id)
        if (body.shared_listing_id or "").strip():
            # This send carries no request id, so a share is refused here and nothing is stored.
            from core import directory_shares
            raise HTTPException(422, directory_shares.NEEDS_REQUEST_ID if directory_shares.enabled() else directory_shares.UNAVAILABLE)
        msg = await pm.send_provider_message(db, user, horse_id=body.horse_id, to_user_id=body.to_user_id,
                                             subject=body.subject, body=body.body, request=request, new_id=new_id)
        await audit.record(
            action="provider.message.sent", user=user, request=request, barn_id=msg.get("barn_id"),
            resource_type="message", resource_id=msg["id"],
            metadata={"horse_id": body.horse_id, "to_user_id": body.to_user_id, "capability": pm.CAPABILITY},
        )
        return msg

    from core.provider_editor_commands import register_messages
    register_messages(router,db,get_current_user,SendIn)
    return router

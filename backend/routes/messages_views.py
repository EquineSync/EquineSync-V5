"""FF-28-R001 PR 1 (#1701 item 13): GET /messages/views, behind COMMS_FEATURES=messages_navigation.

Tells the side menu which Messages views to offer the reader: All (/messaging) and Drafts (/messaging/drafts), for
everyone who reaches /messaging (barn staff, and horse owners, parents and riders; frontend/src/pages/MessagingEntry.jsx).
With the switch off it is not found, so the menu keeps its one Messages item. Unread (/messaging/unread) is offered too
where the opened record is kept (COMMS_FEATURES=opened_state); see core/message_unread.py.

A minor horse owner, parent or rider is offered none (the lead, #1701 comment 7667143793): the participant inbox each view
opens refuses them (participant_inbox.current_context asks resolve_minor_recipients about the reader), so this route
asks the same and answers the same 403. Staff Messaging serves a minor reader (only what names them), so staff keep
their views.
"""
from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import JSONResponse

from core import barn_scope, comms_features
from core.participant_inbox import PARTICIPANT_ROLES
from core.db import db

MESSAGE_READERS = barn_scope.BARN_STAFF_ROLES | PARTICIPANT_ROLES
VIEWS = ["all", "drafts"]


def build_router(get_current_user) -> APIRouter:
    router = APIRouter()

    @router.get("/messages/views")
    async def read_messages_views(user=Depends(get_current_user)):
        if not comms_features.enabled(comms_features.MESSAGES_NAVIGATION):
            raise HTTPException(404, "Not found")
        role = barn_scope.role_of(user)
        if role not in MESSAGE_READERS:
            raise HTTPException(403, "Messages are not part of this account.")
        if role in PARTICIPANT_ROLES:
            from core import minor_communication
            if await minor_communication.resolve_minor_recipients(db, barn_id=user.get("barn_id"), user_ids=[user["id"]]):
                raise HTTPException(403, "Messages are not part of this account.")
        from core import message_unread
        views = ["all", "unread", "drafts"] if message_unread.enabled() else list(VIEWS)
        return JSONResponse({"views": views}, headers={"Cache-Control": "no-store, private"})

    return router

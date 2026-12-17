"""FF-28-R001 PR 1 (#1701 item 13): GET /messages/views, behind COMMS_FEATURES=messages_navigation.

Tells the side menu which Messages views to offer the reader: All (/messaging) and Drafts (/messaging/drafts), for
everyone who reaches /messaging (barn staff, and horse owners, parents and riders; frontend/src/pages/MessagingEntry.jsx).
With the switch off it is not found, so the menu keeps its one Messages item. Unread (/messaging/unread) is offered too
where the opened record is kept (COMMS_FEATURES=opened_state); see core/message_unread.py.

A horse owner, parent or rider is offered views only if the participant inbox each view opens serves them: this route
asks the inbox's own question (participant_inbox.current_context; the lead, #1701 comments 7667143793 and 7694283878), so
a reader it refuses (a minor, a membership that has ended, a status that isn't active, a closed facility) gets this
route's 403, and a later change to the inbox's refusals reaches the menu with no second edit. A reader with no barn and
no active membership is answered before any of those checks (current_context gives None, as the inbox's
context_required does), so they are offered views, as the inbox serves them its choose-a-facility answer (the lead,
#1990 comment 7695930712). Staff Messaging serves a
minor reader (only what names them), so staff keep their views.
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
            from core import participant_inbox
            try:
                await participant_inbox.current_context(db, user)
            except HTTPException as refused:
                if refused.status_code == 403:
                    raise HTTPException(403, "Messages are not part of this account.") from None
                raise
        from core import message_unread
        views = ["all", "unread", "drafts"] if message_unread.enabled() else list(VIEWS)
        return JSONResponse({"views": views}, headers={"Cache-Control": "no-store, private"})

    return router

"""The staff Messaging page opens one conversation (FF-28-R001: a bell
notice's /messaging?conversation=<id>).

GET /messages/{id}/conversation returns the message and the replies in it
(inbox_root_id), oldest first, each under the staff inbox's own rule: the
same barn_scope.message_visibility_clause GET /messages uses, in the
reader's barn. A reply opens its conversation. Staff only: participants
read through the participant inbox (core/participant_inbox) and its
guardian rules. Anything not shown is one no-store 404 with the same words,
so it says nothing about whether, where or why.
"""
from __future__ import annotations

from fastapi import Depends, HTTPException
from fastapi.responses import JSONResponse

from core import barn_scope, message_corrections
from core.minor_communication import message_response_projection
from core.tenancy import barn_filter

PRIVATE = {"Cache-Control": "no-store, private"}
UNAVAILABLE = "This conversation is not available here."


def register_routes(router, db, get_current_user) -> None:
    @router.get("/messages/{message_id}/conversation")
    async def staff_conversation(message_id: str, user=Depends(get_current_user)):
        from core.participant_replies import MAX_REPLIES
        unavailable = HTTPException(404, UNAVAILABLE, headers=PRIVATE)
        if not barn_scope.is_barn_staff(user):
            raise unavailable
        from core.minor_communication import with_minor_reader
        user = await with_minor_reader(db, user)   # founder C47: a minor on staff reads only what names them
        clause = barn_scope.message_visibility_clause(user)
        row = await db.messages.find_one(barn_filter(user, {"id": message_id}), {"_id": 0})
        if not row or not barn_scope.message_visible_to(user, row):
            raise unavailable
        root_id = row.get("inbox_root_id") or row["id"]
        thread = {"$or": [{"id": root_id}, {"inbox_root_id": root_id}]}
        rows = await db.messages.find(barn_filter(user, {"$and": [thread, clause]} if clause else thread),
                                      {"_id": 0}).sort([("created_at", 1), ("id", 1)]).to_list(MAX_REPLIES + 1)
        if not rows:
            raise unavailable
        from core import attachment_scan
        rows = await attachment_scan.clean_attachments_only(db, rows)   # FF-31-R002 PR B
        items = message_corrections.annotate(user, rows, [message_response_projection(r, viewer_id=user.get('id')) for r in rows])
        from core import message_opens
        items = await message_opens.annotate(db, rows, items)   # FF-28-R009 PR 1 (dormant): who opened each
        from core import message_ack_required
        items = message_ack_required.annotate(rows, items)   # FF-28-R009 PR 2 (switched): which ask for acknowledgment
        from core import directory_shares
        items = await directory_shares.annotate(db, rows, items)   # FF-27 D5 (switched): each shared listing as shown now
        return JSONResponse({"conversation_id": root_id, "messages": items}, headers=PRIVATE)

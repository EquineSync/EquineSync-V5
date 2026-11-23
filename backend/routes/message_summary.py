"""FF-01-R003 (R003-3): GET /messages/unread-summary, in its own routes file (the lead, 23 Nov 2026), since
test_build_next_5c_minor_communication_guard pins operations.py's message routes. See core/message_summary.py."""
from __future__ import annotations

from fastapi import APIRouter, Depends, Response

from core import barn_scope, message_summary


def build_router(db, get_current_user) -> APIRouter:
    router = APIRouter()

    @router.get("/messages/unread-summary")
    async def unread_summary(response: Response, user=Depends(get_current_user)):
        # The operating center's readers. Families read Messages through /messages/inbox, under its own acknowledgment
        # rules, so a count from GET /messages' rules is not theirs to clear.
        barn_scope.require_barn_staff(user)
        response.headers["Cache-Control"] = "no-store"
        response.headers["Vary"] = "Authorization, X-Active-Barn"
        return await message_summary.summary(db, user)

    return router

"""Mark only the notifications the reader was shown as read (FF-29-R001).

``POST /notifications/read-all`` marks every unread notification for the user,
including ones on pages the bell never showed and ones that arrived after the
list was fetched. The bell instead sends the ids it displayed, and only those
are marked. Read is a marker on the notification alone: no other field is
touched, so any action the notification asks for stays open in its own domain.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Annotated, List

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field

# The list route returns at most 200 notifications per page.
MAX_DISPLAYED_IDS = 200
MAX_ID_LENGTH = 128


class DisplayedReadIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ids: List[Annotated[str, Field(min_length=1, max_length=MAX_ID_LENGTH)]] = Field(
        min_length=1, max_length=MAX_DISPLAYED_IDS)


def build_router(db, get_current_user) -> APIRouter:
    router = APIRouter()

    @router.post("/notifications/read-displayed")
    async def mark_displayed_read(body: DisplayedReadIn, user=Depends(get_current_user)):
        ids = list(dict.fromkeys(body.ids))
        result = await db.notifications.update_many(
            {"user_id": user["id"], "id": {"$in": ids}, "read_at": None},
            {"$set": {"read_at": datetime.now(timezone.utc).isoformat()}},
        )
        return {"ok": True, "marked": result.modified_count}

    return router

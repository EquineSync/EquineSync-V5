"""Help on a horse's profile (founder, 8 Nov 2026, item 9): who to turn to for this horse. See core/care_horse_help.py.

Mounted only when ``CARE_HORSE_HELP_ENABLED`` is true. Read-only: nothing is written or sent.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse

from core import care_horse_help as help_


def build_router(*, db, get_current_user) -> APIRouter:
    router = APIRouter(tags=["care-horse-help"])

    @router.get("/horses/{horse_id}/help")
    async def horse_help(horse_id: str, user=Depends(get_current_user)):
        return JSONResponse(await help_.help_list(db, user, horse_id), headers={"Cache-Control": "no-store, private"})

    return router

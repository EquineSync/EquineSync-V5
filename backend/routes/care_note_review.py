"""The barn's review of its legacy notes (owner transparency T5). See core/care_note_review.py.

Mounted only when CARE_NOTES_REVIEW_ENABLED is true for the environment; every route also answers 404 unless
CARE_NOTES_RELEASE_FROM is set, and 403 unless the person is barn management. Each action is audited before it
is applied.
"""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Body, Depends, Request
from fastapi.responses import JSONResponse

from core import care_note_review as review

_PRIVATE = {"Cache-Control": "no-store, private"}


def build_router(*, db, get_current_user) -> APIRouter:
    router = APIRouter(tags=["care-legacy-notes"])

    @router.get("/care/legacy-notes")
    async def list_items(horse_id: Optional[str] = None, user=Depends(get_current_user)):
        return JSONResponse(await review.legacy_items(db, user, horse_id), headers=_PRIVATE)

    @router.post("/care/legacy-notes/release-all")
    async def release_all(request: Request, body: dict = Body(...), user=Depends(get_current_user)):
        return JSONResponse(await review.release_all(db, user, body, request=request), headers=_PRIVATE)

    @router.post("/care/legacy-notes/{kind}/{item_id}/release")
    async def release_one(kind: str, item_id: str, request: Request, body: dict = Body(...),
                          user=Depends(get_current_user)):
        return JSONResponse(await review.release_one(db, user, kind, item_id, body, request=request), headers=_PRIVATE)

    @router.post("/care/legacy-notes/{kind}/{item_id}/move")
    async def move(kind: str, item_id: str, request: Request, body: dict = Body(...), user=Depends(get_current_user)):
        return JSONResponse(await review.move_to_staff_note(db, user, kind, item_id, body, request=request),
                            headers=_PRIVATE)

    @router.post("/care/legacy-notes/{kind}/{item_id}/resume-move")
    async def resume_move(kind: str, item_id: str, request: Request, body: dict = Body(...),
                          user=Depends(get_current_user)):
        return JSONResponse(await review.resume_move(db, user, kind, item_id, body, request=request), headers=_PRIVATE)

    @router.post("/care/legacy-notes/{kind}/{item_id}/release-claim")
    async def release_claim(kind: str, item_id: str, request: Request, body: dict = Body(...),
                            user=Depends(get_current_user)):
        return JSONResponse(await review.release_claim(db, user, kind, item_id, body, request=request), headers=_PRIVATE)

    return router

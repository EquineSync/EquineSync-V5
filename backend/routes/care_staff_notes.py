"""Staff notes on a horse, outside care notes (owner transparency T3). See core/care_staff_notes.py.

Mounted only when ``CARE_STAFF_NOTES_ENABLED`` is true for the environment.
Barn staff (a trainer on horses assigned to them) read and write; the author
or barn management edits and archives. Each write leaves an audit row that
names the horse and the note, never its text.
"""
from __future__ import annotations

from fastapi import APIRouter, Body, Depends, Request
from fastapi.responses import JSONResponse

from core import audit
from core import care_staff_notes as notes_
from core.tenancy import resolve_barn_id

_PRIVATE = {"Cache-Control": "no-store, private"}


def build_router(*, db, get_current_user) -> APIRouter:
    router = APIRouter(tags=["care-staff-notes"])

    async def _audit(action, user, barn_id, request, horse_id, note_id):
        await audit.record(action=f"care.staff_note.{action}", user=user, barn_id=barn_id, request=request,
                           resource_type="horse_staff_note", resource_id=note_id,
                           metadata={"horse_id": horse_id}, _db=db)

    @router.get("/horses/{horse_id}/staff-notes")
    async def list_notes(horse_id: str, include_archived: bool = False, user=Depends(get_current_user)):
        items = await notes_.list_for(db, user=user, barn_id=resolve_barn_id(user), horse_id=horse_id,
                                      include_archived=include_archived)
        return JSONResponse({"items": items}, headers=_PRIVATE)

    @router.post("/horses/{horse_id}/staff-notes")
    async def write(horse_id: str, request: Request, body: dict = Body(...), user=Depends(get_current_user)):
        barn_id = resolve_barn_id(user)
        result = await notes_.write(db, user=user, barn_id=barn_id, horse_id=horse_id, body=body)
        if not result["replayed"]:
            await _audit("written", user, barn_id, request, horse_id, result["note"]["id"])
        return JSONResponse(result, headers=_PRIVATE)

    @router.patch("/horses/{horse_id}/staff-notes/{note_id}")
    async def edit(horse_id: str, note_id: str, request: Request, body: dict = Body(...),
                   user=Depends(get_current_user)):
        barn_id = resolve_barn_id(user)
        result = await notes_.edit(db, user=user, barn_id=barn_id, horse_id=horse_id, note_id=note_id, body=body)
        await _audit("edited", user, barn_id, request, horse_id, note_id)
        return JSONResponse(result, headers=_PRIVATE)

    @router.post("/horses/{horse_id}/staff-notes/{note_id}/archive")
    async def archive(horse_id: str, note_id: str, request: Request, body: dict = Body(...),
                      user=Depends(get_current_user)):
        barn_id = resolve_barn_id(user)
        result = await notes_.archive(db, user=user, barn_id=barn_id, horse_id=horse_id, note_id=note_id, body=body)
        await _audit("archived", user, barn_id, request, horse_id, note_id)
        return JSONResponse(result, headers=_PRIVATE)

    return router

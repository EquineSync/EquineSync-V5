"""FU-HLC-01 slice 1: a horse's profile photo (core/horse_photo.py), behind ``HLC_FEATURES=horse_profile_photo``.

    POST   /horses/{horse_id}/photo/upload-intent        two signed upload links: the display copy and the thumbnail
    POST   /horses/{horse_id}/photo/{media_id}/confirm   checks what was uploaded and makes it the horse's photo
    DELETE /horses/{horse_id}/photo                      removes the photo (and a typed address)

With the switch off every route answers 404 before a session or what the body holds is looked at; only an
upload-intent body sent as JSON that does not parse is answered before that (FastAPI's 422, or 400 if it cannot be
decoded). With it on: a session, the facility gate (as PATCH /horses/{id}:
these are writes, refused while the barn is read-only), then the profile's own rule in core/media_attachments.py,
through ``horse_profile_writes.editable_horse``. As on PATCH, a JSON object is read only after the rule
(``media_attachments._declared``), so someone the rule refuses gets the rule's answer whatever the object holds; JSON
that is not an object gets FastAPI's 422 before the rule.
"""
from __future__ import annotations

from typing import Any, Dict

from fastapi import APIRouter, Depends, HTTPException, Request

from core import horse_photo
from core import media_attachments as ma


def _switched_on() -> None:
    if not horse_photo.enabled():
        raise HTTPException(404, ma.SWITCHED_OFF)


def build_router(*, db, get_current_user, require_active_facility) -> APIRouter:
    # The switch first, so with it off the routes are not there for anyone; then the facility gate.
    router = APIRouter(tags=["horse-photos"],
                       dependencies=[Depends(_switched_on), Depends(require_active_facility)])

    @router.post("/horses/{horse_id}/photo/upload-intent", status_code=201)
    async def start_photo_upload(horse_id: str, body: Dict[str, Any], request: Request,
                                 user=Depends(get_current_user)):
        files = {name: value for name, value in body.items() if name != "statement_key"}
        return await ma.create_intent(db, user, horse_photo.SPEC, horse_id, files,
                                      statement_key=body.get("statement_key"), request=request)

    @router.post("/horses/{horse_id}/photo/{media_id}/confirm")
    async def confirm_photo(horse_id: str, media_id: str, request: Request, user=Depends(get_current_user)):
        photo = await ma.confirm(db, user, horse_photo.SPEC, horse_id, media_id, request=request)
        return {"photo": {**photo, "can_edit": True, "statement": horse_photo.none_block(True)["statement"]}}

    @router.delete("/horses/{horse_id}/photo")
    async def remove_photo(horse_id: str, request: Request, user=Depends(get_current_user)):
        removed = await ma.remove(db, user, horse_photo.SPEC, horse_id, request=request)
        return {"photo": horse_photo.none_block(True), "removed": removed["removed"]}

    return router

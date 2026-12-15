"""Trainer-owned rider programs and authorized profile progress (#1738)."""

from typing import Any

from fastapi import APIRouter, Depends, Response
from core import rider_programs as programs


def build_router(*, db, get_current_user):
    async def private_feature(response: Response):
        if not programs.enabled():
            programs.denied()
        response.headers["Cache-Control"] = "private, no-store"

    router = APIRouter(tags=["rider programs"], dependencies=[Depends(private_feature)])

    @router.get("/rider-programs")
    async def catalog(user=Depends(get_current_user)):
        return await programs.catalog(db, user)

    @router.post("/rider-programs")
    async def create(body: dict[str, Any], user=Depends(get_current_user)):
        return await programs.command(db, user, "create", "", body)

    @router.post("/rider-programs/copy-starter")
    async def copy_starter(body: dict[str, Any], user=Depends(get_current_user)):
        return await programs.command(db, user, "copy", "", body)

    @router.post("/rider-programs/{program_id}/revisions")
    async def revise(program_id: str, body: dict[str, Any], user=Depends(get_current_user)):
        return await programs.command(db, user, "revise", program_id, body)

    @router.get("/riders/{rider_id}/program")
    async def progress(rider_id: str, user=Depends(get_current_user)):
        return await programs.progress(db, user, rider_id)

    @router.get("/riders/{rider_id}/program/history/{enrollment_id}")
    async def earlier(rider_id: str, enrollment_id: str, user=Depends(get_current_user)):
        return await programs.progress(db, user, rider_id, previous=enrollment_id)

    @router.post("/riders/{rider_id}/program/{action}")
    async def update(rider_id: str, action: str, body: dict[str, Any], user=Depends(get_current_user)):
        if action not in {"enroll", "mark", "advance"}:
            programs.denied()
        return await programs.command(db, user, action, rider_id, body)

    return router

"""Grouped provider visits organised by the barn (FF-10-R004..R006). See core/care_group_visits.py.

Mounted only when ``CARE_GROUP_VISITS_ENABLED`` is true for the environment. Barn management creates, edits,
fills, opens sign-up for, sends and cancels a group visit and reads its preparation; the horse's owner side signs
its own horse up and reads its own rows and the visit's arrangements. Every change is audited and kept on the group visit with its before and after.
"""
from __future__ import annotations

from fastapi import APIRouter, Body, Depends, Request

from core import audit
from core import care_group_visits as gv
from core.tenancy import resolve_barn_id


def build_router(*, db, get_current_user) -> APIRouter:
    router = APIRouter(tags=["care-group-visits"])

    async def _audit(action, user, barn_id, request, gid, metadata=None):
        await audit.record(action=f"care.group_visit.{action}", user=user, barn_id=barn_id, request=request,
                           resource_type="care_group_visit", resource_id=gid, metadata=metadata or {}, _db=db)

    @router.post("/care/group-visits")
    async def create(request: Request, body: dict = Body(...), user=Depends(get_current_user)):
        barn_id = resolve_barn_id(user)
        result = await gv.create(db, user, barn_id, body)
        if not result["replayed"]:
            await _audit("created", user, barn_id, request, result["group_visit"]["id"])
        return result

    @router.get("/care/group-visits")
    async def list_visits(user=Depends(get_current_user)):
        return {"items": await gv.list_for(db, user, resolve_barn_id(user))}

    @router.get("/care/group-visits/providers")   # before /{gid}, so it is never read as a group id
    async def providers(user=Depends(get_current_user)):
        return {"items": await gv.provider_options(db, user, resolve_barn_id(user))}

    @router.get("/care/group-visits/{gid}")
    async def get_visit(gid: str, user=Depends(get_current_user)):
        return await gv.get(db, user, resolve_barn_id(user), gid)

    @router.patch("/care/group-visits/{gid}")
    async def edit(gid: str, request: Request, body: dict = Body(...), user=Depends(get_current_user)):
        barn_id = resolve_barn_id(user)
        body = dict(body or {})
        expected = body.pop("expected_version", None)
        result = await gv.edit(db, user, barn_id, gid, body, expected)
        if result["changed"]:
            await _audit("edited", user, barn_id, request, gid, {"fields": sorted(body)})
        return result

    @router.put("/care/group-visits/{gid}/roster/{horse_id}")
    async def set_roster(gid: str, horse_id: str, request: Request, body: dict = Body(default={}),
                         user=Depends(get_current_user)):
        barn_id = resolve_barn_id(user)
        result = await gv.set_roster(db, user, barn_id, gid, horse_id, body)
        await _audit("roster_set", user, barn_id, request, gid, {"horse_id": horse_id})
        return result

    @router.delete("/care/group-visits/{gid}/roster/{horse_id}")
    async def remove(gid: str, horse_id: str, request: Request, user=Depends(get_current_user)):
        barn_id = resolve_barn_id(user)
        result = await gv.remove_from_roster(db, user, barn_id, gid, horse_id)
        await _audit("roster_removed", user, barn_id, request, gid, {"horse_id": horse_id})
        return result

    @router.post("/care/group-visits/{gid}/sign-up/{horse_id}")
    async def sign_up(gid: str, horse_id: str, request: Request, body: dict = Body(default={}),
                      user=Depends(get_current_user)):
        barn_id = resolve_barn_id(user)
        result = await gv.sign_up(db, user, barn_id, gid, horse_id, body)
        await _audit("signed_up", user, barn_id, request, gid, {"horse_id": horse_id, "late": result["late"]})
        return result

    @router.post("/care/group-visits/{gid}/send")
    async def send(gid: str, request: Request, body: dict = Body(default={}), user=Depends(get_current_user)):
        barn_id = resolve_barn_id(user)
        result = await gv.send(db, user, barn_id, gid, body)
        await _audit("sent", user, barn_id, request, gid,
                     {"request_id": result["request"]["id"], "version": result["group_visit"]["send_version"]})
        return result

    @router.post("/care/group-visits/{gid}/cancel")
    async def cancel(gid: str, request: Request, body: dict = Body(default={}), user=Depends(get_current_user)):
        barn_id = resolve_barn_id(user)
        result = await gv.cancel(db, user, barn_id, gid, (body or {}).get("reason"))
        await _audit("cancelled", user, barn_id, request, gid)
        return result

    @router.post("/care/group-visits/{gid}/open-sign-up")
    async def open_sign_up(gid: str, request: Request, user=Depends(get_current_user)):
        barn_id = resolve_barn_id(user)
        result = await gv.open_sign_up(db, user, barn_id, gid)
        await _audit("signup_opened", user, barn_id, request, gid, {"told": result["told"]})
        return result

    @router.get("/care/group-visits/{gid}/prep")
    async def prep(gid: str, user=Depends(get_current_user)):
        return await gv.prep(db, user, resolve_barn_id(user), gid)

    return router

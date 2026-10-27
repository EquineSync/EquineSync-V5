"""routes/adulthood.py — the adulthood transition (FF-04-R013). See core/adulthood.py.

All routes 404 unless ``IDENTITY_FEATURES`` names ``adulthood_transition``.

Barn routes (``build_router``, mounted with the facility dependencies):
  GET  /student-profiles/{id}/adulthood-transition                a guardian, the rider or barn management
  POST /student-profiles/{id}/adulthood-transition/continuation   a guardian opts in or out (billing, horse care)

Rider routes (``build_me_router``, mounted without them, so an adult rider can
always end a guardian's access whatever the barn's billing state):
  GET  /me/guardian-continuations                  the adult rider's continuing guardians
  POST /me/guardian-continuations/{link_id}/end    the adult rider ends one
"""
from __future__ import annotations

from typing import Any, Dict, List

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from core import adulthood
from core import audit
from core import barn_scope
from core.minor_safety import GUARDIAN_LINK_ACTIVE, GUARDIAN_LINK_COLLECTION, MINOR_STATUS_ADULT, STUDENT_PROFILE_COLLECTION
from core.tenancy import resolve_barn_id


class ContinuationIn(BaseModel):
    billing: bool = False
    horse_care: bool = False


def _require_enabled() -> None:
    if not adulthood.enabled():
        raise HTTPException(404, "Not found")


def build_router(*, db, get_current_user) -> APIRouter:
    router = APIRouter(tags=["adulthood-transition"])

    async def _profile(profile_id: str) -> Dict[str, Any]:
        profile = await db[STUDENT_PROFILE_COLLECTION].find_one({"id": profile_id}, {"_id": 0})
        if not profile:
            raise HTTPException(404, "Student profile not found")
        return profile

    async def _guardian_link(profile: Dict[str, Any], user: Dict[str, Any]):
        return await db[GUARDIAN_LINK_COLLECTION].find_one(
            {"student_profile_id": profile["id"], "guardian_user_id": user.get("id"), "status": GUARDIAN_LINK_ACTIVE},
            {"_id": 0})

    def _is_management_of(profile: Dict[str, Any], user: Dict[str, Any]) -> bool:
        return barn_scope.is_barn_management(user) and profile.get("barn_id") == resolve_barn_id(user)

    @router.get("/student-profiles/{profile_id}/adulthood-transition")
    async def read_case(profile_id: str, user=Depends(get_current_user)):
        _require_enabled()
        profile = await _profile(profile_id)
        case = await adulthood.case_for(db, profile_id)
        if _is_management_of(profile, user):
            return {"case": adulthood.view_for(case, audience="management")}
        link = await _guardian_link(profile, user)
        if link:
            return {"case": adulthood.view_for(case, audience="guardian", link_id=link["id"])}
        if user.get("id") in await adulthood.rider_user_ids(db, profile):
            return {"case": adulthood.view_for(case, audience="rider")}
        raise HTTPException(404, "Student profile not found")

    @router.post("/student-profiles/{profile_id}/adulthood-transition/continuation")
    async def set_continuation(profile_id: str, body: ContinuationIn, request: Request, user=Depends(get_current_user)):
        _require_enabled()
        profile = await _profile(profile_id)
        link = await _guardian_link(profile, user)
        if not link:
            raise HTTPException(403, "Only a current guardian of this rider can choose to continue.")
        case = await adulthood.open_case(db, profile)
        if case is None:
            raise HTTPException(409, "This rider's adulthood is not yet within 30 days, or no birthdate is recorded.")
        try:
            case = await adulthood.set_continuation(db, case, link, billing=body.billing, horse_care=body.horse_care,
                                                    actor_id=user["id"])
        except adulthood.ContinuationRefused as refused:
            raise HTTPException(409, str(refused)) from None
        await audit.record(action="adulthood.continuation_set", user=user, request=request,
                           resource_type="adulthood_transition", resource_id=case["id"],
                           metadata={"billing": body.billing, "horse_care": body.horse_care})
        return {"case": adulthood.view_for(case, audience="guardian", link_id=link["id"])}

    return router


def build_me_router(*, db, get_current_user) -> APIRouter:
    router = APIRouter(tags=["adulthood-transition"])

    async def _my_profile_ids(user: Dict[str, Any]) -> List[str]:
        ids = set()
        if user.get("student_profile_id"):
            ids.add(user["student_profile_id"])
        for row in await db[STUDENT_PROFILE_COLLECTION].find({"linked_user_id": user.get("id")},
                                                             {"_id": 0, "id": 1}).to_list(10):
            ids.add(row["id"])
        if not ids:
            return []
        adult = await db[STUDENT_PROFILE_COLLECTION].find(
            {"id": {"$in": sorted(ids)}, "minor_status": MINOR_STATUS_ADULT}, {"_id": 0, "id": 1}).to_list(10)
        return [row["id"] for row in adult]

    @router.get("/me/guardian-continuations")
    async def my_continuations(user=Depends(get_current_user)):
        _require_enabled()
        ids = await _my_profile_ids(user)
        links = await db[GUARDIAN_LINK_COLLECTION].find(
            {"student_profile_id": {"$in": ids}, "status": adulthood.LINK_CONTINUING},
            {"_id": 0, "id": 1, "guardian_user_id": 1, "continuation": 1}).to_list(20) if ids else []
        names = {u["id"]: u.get("full_name") for u in await db.users.find(
            {"id": {"$in": [link["guardian_user_id"] for link in links]}}, {"_id": 0, "id": 1, "full_name": 1}).to_list(20)}
        return {"items": [{"id": link["id"], "guardian_name": names.get(link["guardian_user_id"]),
                           "continuation": link.get("continuation")} for link in links]}

    @router.post("/me/guardian-continuations/{link_id}/end")
    async def end_continuation(link_id: str, request: Request, user=Depends(get_current_user)):
        _require_enabled()
        ids = await _my_profile_ids(user)
        link = await db[GUARDIAN_LINK_COLLECTION].find_one(
            {"id": link_id, "student_profile_id": {"$in": ids}, "status": adulthood.LINK_CONTINUING},
            {"_id": 0}) if ids else None
        if not link:
            raise HTTPException(404, "Continued access not found")
        await adulthood.end_continuation(db, link)
        await audit.record(action="adulthood.continuation_ended", user=user, request=request,
                           resource_type="guardian_link", resource_id=link_id)
        return {"ok": True, "status": "revoked"}

    return router

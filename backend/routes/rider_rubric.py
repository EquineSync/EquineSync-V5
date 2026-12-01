"""The rider assessment rubric, each barn's rubric settings, and recorded assessments (FF-16-R008).
See core/rider_rubric.py and core/rider_assessments.py.

Every route answers 404 unless ``TRAINING_FEATURES`` names ``assessments``.
"""
from __future__ import annotations

from typing import Any, Dict

from fastapi import APIRouter, Body, Depends, Request

from core import audit
from core import rider_assessments as ra
from core import rider_rubric as rr


def build_router(*, db, get_current_user) -> APIRouter:
    router = APIRouter(tags=["rider rubric"])

    @router.get("/rider-rubric")
    async def read(user=Depends(get_current_user)):
        rr.require_enabled()
        return await rr.read(db, user)

    @router.get("/rider-rubric/settings")
    async def read_settings(user=Depends(get_current_user)):
        rr.require_enabled()
        return await rr.read_settings(db, user)

    @router.put("/rider-rubric/settings")
    async def update_settings(request: Request, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        rr.require_enabled()
        view = await rr.update_settings(db, user, body)
        await audit.record(action="rider_rubric.settings_changed", user=user, request=request, resource_type="rider_rubric_settings",
                           resource_id=view["barn_id"], outcome="success", status_code=200,
                           metadata={"version": view["version"], "disciplines_off": view["disciplines_off"]}, _db=db)
        return view

    @router.get("/riders/{rider_id}/assessments")
    async def read_assessments(rider_id: str, user=Depends(get_current_user)):
        rr.require_enabled()
        return await ra.staff_view(db, user, rider_id)

    @router.get("/my-assessments/{rider_id}")
    async def family_assessments(rider_id: str, user=Depends(get_current_user)):
        rr.require_enabled()
        return await ra.family_view(db, user, rider_id)

    @router.post("/riders/{rider_id}/assessments")
    async def record_assessment(rider_id: str, request: Request, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        rr.require_enabled()
        view, signed = await ra.record(db, user, rider_id, body)
        if signed:  # a replay's signature is already recorded
            await audit.record(action="rider_assessment.signed", user=user, request=request, resource_type="rider_assessment",
                               resource_id=view["id"], outcome="success", status_code=200,
                               metadata={"rider_id": view["rider_id"], "discipline": view["discipline"], "level": view["level"],
                                         "version": view["version"]}, _db=db)
        # After the audit, and never raising: once per version, and a retried request writes a lost notice.
        await ra.notify_guardians(db, user, view, fresh=signed, request=request)
        await ra.release_held_notices_for_rider(db, user, view["rider_id"], request=request)  # C34
        return view

    @router.post("/rider-assessments/{assessment_id}/corrections")
    async def correct_assessment(assessment_id: str, request: Request, body: Dict[str, Any] = Body(...),
                                 user=Depends(get_current_user)):
        rr.require_enabled()
        view, signed = await ra.correct(db, user, assessment_id, body)
        if signed:
            await audit.record(action="rider_assessment.corrected", user=user, request=request, resource_type="rider_assessment",
                               resource_id=view["id"], outcome="success", status_code=200,
                               metadata={"rider_id": view["rider_id"], "corrects_id": view["corrects_id"],
                                         "version": view["version"],
                                         # C34: management corrected a minor whose guardian link had lapsed
                                         "guardian_link_lapsed": bool(view.get("guardian_link_lapsed"))}, _db=db)
        if not signed and view.get("guardian_link_lapsed"):
            await ra.replay_held_correction(db, user, view, request=request)
            return view
        await ra.notify_guardians(db, user, view, fresh=signed, request=request)
        if not view.get("guardian_link_lapsed"):
            await ra.release_held_notices_for_rider(db, user, view["rider_id"], request=request)
        return view

    return router

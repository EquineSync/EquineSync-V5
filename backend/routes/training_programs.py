"""Training programs and horse enrollment (FF-13-R001). See core/training_programs.py.

Every route answers 404 unless ``TRAINING_FEATURES`` names ``programs``.
"""
from __future__ import annotations

from typing import Any, Dict

from fastapi import APIRouter, Body, Depends, HTTPException, Request

from core import audit, training_features
from core import training_programs as tp


def build_router(*, db, get_current_user) -> APIRouter:
    router = APIRouter(tags=["training-programs"])

    def _on() -> None:
        if not training_features.enabled(training_features.PROGRAMS):
            raise HTTPException(404, "Not found")

    async def _audit(action: str, user, request: Request, kind: str, resource_id: str, metadata: Dict[str, Any]) -> None:
        await audit.record(action=action, user=user, request=request, resource_type=kind,
                           resource_id=resource_id, outcome="success", status_code=200, metadata=metadata, _db=db)

    @router.get("/training-programs")
    async def list_programs(user=Depends(get_current_user)):
        _on()
        return await tp.list_programs(db, user)

    @router.post("/training-programs")
    async def create_program(request: Request, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        _on()
        view = await tp.create_program(db, user, body)
        await _audit("training_program.created", user, request, "training_program", view["id"], {"terms_version": view["terms_version"]})
        return view

    @router.put("/training-programs/{program_id}/terms")
    async def update_terms(program_id: str, request: Request, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        _on()
        view = await tp.update_terms(db, user, program_id, body)
        await _audit("training_program.terms_changed", user, request, "training_program", program_id, {"terms_version": view["terms_version"]})
        return view

    @router.post("/training-programs/{program_id}/archive")
    async def archive(program_id: str, request: Request, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        _on()
        view = await tp.archive_program(db, user, program_id, body)
        await _audit("training_program.archived", user, request, "training_program", program_id, {})
        return view

    @router.get("/horses/{horse_id}/training-enrollments")
    async def enrollments(horse_id: str, user=Depends(get_current_user)):
        _on()
        return await tp.enrollments_view(db, user, horse_id)

    @router.post("/training-enrollments")
    async def propose(request: Request, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        _on()
        view = await tp.propose_enrollment(db, user, body)
        await _audit("training_enrollment.proposed", user, request, "training_enrollment", view["id"],
                     {"horse_id": view["horse_id"], "program_id": view["program_id"], "terms_version": view["terms_version"]})
        return view

    @router.post("/training-enrollments/{enrollment_id}/decision")
    async def decide(enrollment_id: str, request: Request, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        _on()
        view = await tp.decide_enrollment(db, user, enrollment_id, body)
        await _audit("training_enrollment.decided", user, request, "training_enrollment", enrollment_id,
                     {"state": view["state"], "terms_version": view["terms_version"]})
        return view

    @router.post("/training-enrollments/{enrollment_id}/end")
    async def end(enrollment_id: str, request: Request, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        _on()
        view = await tp.end_enrollment(db, user, enrollment_id, body)
        await _audit("training_enrollment.ended", user, request, "training_enrollment", enrollment_id, {"effective_to": view["effective_to"]})
        return view

    return router

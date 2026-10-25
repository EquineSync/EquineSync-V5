"""Event duties and the return checklist (FF-17-R009). See core/training_event_duties.py.

Every route answers 404 unless ``TRAINING_FEATURES`` names ``events``.
"""
from __future__ import annotations

from typing import Any, Dict

from fastapi import APIRouter, Body, Depends, HTTPException, Request

from core import audit, training_features
from core import training_event_duties as duties


def build_router(*, db, get_current_user) -> APIRouter:
    router = APIRouter(tags=["training-events"])

    def _on() -> None:
        if not training_features.enabled(training_features.EVENTS):
            raise HTTPException(404, "Not found")

    async def _audit(action: str, user, request: Request, event_id: str, metadata: Dict[str, Any]) -> None:
        await audit.record(action=action, user=user, request=request, resource_type="training_event",
                           resource_id=event_id, outcome="success", status_code=200, metadata=metadata, _db=db)

    @router.get("/training-events/{event_id}/duties")
    async def view(event_id: str, user=Depends(get_current_user)):
        _on()
        return await duties.duties_view(db, user, event_id)

    @router.put("/training-events/{event_id}/duties/plan")
    async def plan(event_id: str, request: Request, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        _on()
        result = await duties.set_plan(db, user, event_id, body)
        await _audit("training_event.duties_planned", user, request, event_id, {"version": result["version"]})
        return result

    @router.post("/training-events/{event_id}/duties/attendance")
    async def attendance(event_id: str, request: Request, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        _on()
        result = await duties.record_agreement(db, user, event_id, body)
        await _audit("training_event.attendance_agreed", user, request, event_id,
                     {"rider_id": body.get("rider_id"), "scope": body.get("scope")})
        return result

    @router.post("/training-events/{event_id}/duties/items/{item_id}/assign")
    async def assign(event_id: str, item_id: str, request: Request, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        _on()
        result = await duties.assign(db, user, event_id, item_id, body)
        await _audit("training_event.duty_assigned", user, request, event_id, {"item_id": item_id})
        return result

    @router.post("/training-events/{event_id}/duties/items/{item_id}/outcome")
    async def outcome(event_id: str, item_id: str, request: Request, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        _on()
        result = await duties.record_outcome(db, user, event_id, item_id, body)
        await _audit("training_event.duty_outcome", user, request, event_id, {"item_id": item_id, "status": body.get("status")})
        return result

    return router

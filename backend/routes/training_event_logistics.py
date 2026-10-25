"""Event transport, stabling and preparation (FF-17-R004). See core/training_event_logistics.py.

Every route answers 404 unless ``TRAINING_FEATURES`` names ``events``.
"""
from __future__ import annotations

from typing import Any, Dict

from fastapi import APIRouter, Body, Depends, HTTPException, Request

from core import audit, training_features
from core import training_event_logistics as logistics


def build_router(*, db, get_current_user) -> APIRouter:
    router = APIRouter(tags=["training-events"])

    def _on() -> None:
        if not training_features.enabled(training_features.EVENTS):
            raise HTTPException(404, "Not found")

    async def _audit(action: str, user, request: Request, event_id: str, metadata: Dict[str, Any]) -> None:
        await audit.record(action=action, user=user, request=request, resource_type="training_event",
                           resource_id=event_id, outcome="success", status_code=200, metadata=metadata, _db=db)

    @router.get("/training-events/{event_id}/logistics")
    async def view(event_id: str, user=Depends(get_current_user)):
        _on()
        return await logistics.logistics_view(db, user, event_id)

    @router.post("/training-events/{event_id}/trips")
    async def create_trip(event_id: str, request: Request, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        _on()
        result = await logistics.create_trip(db, user, event_id, body)
        await _audit("training_event.trip_planned", user, request, event_id, {"trips": len(result["trips"])})
        return result

    @router.patch("/training-events/{event_id}/trips/{trip_id}")
    async def update_trip(event_id: str, trip_id: str, request: Request, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        _on()
        result = await logistics.update_trip(db, user, event_id, trip_id, body)
        await _audit("training_event.trip_updated", user, request, event_id, {"trip_id": trip_id})
        return result

    @router.post("/training-events/{event_id}/trips/{trip_id}/cancel")
    async def cancel_trip(event_id: str, trip_id: str, request: Request, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        _on()
        result = await logistics.cancel_trip(db, user, event_id, trip_id, body)
        await _audit("training_event.trip_cancelled", user, request, event_id, {"trip_id": trip_id})
        return result

    @router.post("/training-events/{event_id}/trips/{trip_id}/observations")
    async def observe(event_id: str, trip_id: str, request: Request, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        _on()
        result = await logistics.observe(db, user, event_id, trip_id, body)
        await _audit("training_event.trip_observed", user, request, event_id,
                     {"trip_id": trip_id, "kind": body.get("kind"), "corrects": body.get("corrects_observation_id")})
        return result

    @router.post("/training-events/{event_id}/trips/{trip_id}/checklist/{item_id}")
    async def checklist(event_id: str, trip_id: str, item_id: str, request: Request, body: Dict[str, Any] = Body(...),
                        user=Depends(get_current_user)):
        _on()
        result = await logistics.checklist_item(db, user, event_id, trip_id, item_id, body)
        await _audit("training_event.trip_checklist", user, request, event_id, {"trip_id": trip_id, "item_id": item_id})
        return result

    @router.put("/training-events/{event_id}/stabling/{horse_id}")
    async def stabling(event_id: str, horse_id: str, request: Request, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        _on()
        result = await logistics.set_stabling(db, user, event_id, horse_id, body)
        await _audit("training_event.stabling_set", user, request, event_id, {"horse_id": horse_id})
        return result

    return router

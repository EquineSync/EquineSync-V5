"""Group and personal itineraries (FF-17-R007). See core/training_event_itinerary.py.

Every route answers 404 unless ``TRAINING_FEATURES`` names ``events``.
"""
from __future__ import annotations

from typing import Any, Dict

from fastapi import APIRouter, Body, Depends, HTTPException, Request

from core import audit, training_features
from core import training_event_itinerary as itinerary


def build_router(*, db, get_current_user) -> APIRouter:
    router = APIRouter(tags=["training-events"])

    def _on() -> None:
        if not training_features.enabled(training_features.EVENTS):
            raise HTTPException(404, "Not found")

    async def _audit(action: str, user, request: Request, event_id: str, metadata: Dict[str, Any]) -> None:
        await audit.record(action=action, user=user, request=request, resource_type="training_event",
                           resource_id=event_id, outcome="success", status_code=200, metadata=metadata, _db=db)

    @router.get("/training-events/{event_id}/itinerary")
    async def view(event_id: str, user=Depends(get_current_user)):
        _on()
        return await itinerary.itinerary_view(db, user, event_id)

    @router.post("/training-events/{event_id}/itinerary/acknowledge")
    async def acknowledge(event_id: str, request: Request, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        _on()
        result = await itinerary.acknowledge(db, user, event_id, body)
        await _audit("training_event.itinerary_acknowledged", user, request, event_id, {"version": result["acknowledged_version"]})
        return result

    @router.put("/training-events/{event_id}/location-consent")
    async def location_consent(event_id: str, request: Request, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        _on()
        result = await itinerary.set_location_consent(db, user, event_id, body)
        await _audit("training_event.location_consent_changed", user, request, event_id, {"consented": body["consented"]})
        return result

    return router

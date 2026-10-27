"""Actual event results, review and publication (FF-17-R011). See core/training_event_results.py.

Every route answers 404 unless ``TRAINING_FEATURES`` names both ``events`` and ``results``.
"""
from __future__ import annotations

from typing import Any, Dict

from fastapi import APIRouter, Body, Depends, HTTPException, Request

from core import audit, training_features
from core import training_event_results as results


def build_router(*, db, get_current_user) -> APIRouter:
    router = APIRouter(tags=["training-events"])

    def _on() -> None:
        if not (training_features.enabled(training_features.EVENTS) and training_features.enabled(training_features.RESULTS)):
            raise HTTPException(404, "Not found")

    async def _audit(action: str, user, request: Request, event_id: str, metadata: Dict[str, Any]) -> None:
        await audit.record(action=action, user=user, request=request, resource_type="training_event",
                           resource_id=event_id, outcome="success", status_code=200, metadata=metadata, _db=db)

    @router.get("/training-events/{event_id}/results")
    async def view(event_id: str, user=Depends(get_current_user)):
        _on()
        return await results.results_view(db, user, event_id)

    @router.put("/training-events/{event_id}/entries/{entry_id}/result")
    async def record(event_id: str, entry_id: str, request: Request, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        _on()
        view = await results.record_result(db, user, event_id, entry_id, body)
        await _audit("training_event.result_recorded", user, request, event_id,
                     {"entry_id": entry_id, "outcome": body.get("outcome"), "source_kind": (body.get("source") or {}).get("kind")})
        return view

    @router.put("/training-events/{event_id}/entries/{entry_id}/review")
    async def review(event_id: str, entry_id: str, request: Request, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        _on()
        view = await results.review_result(db, user, event_id, entry_id, body)
        await _audit("training_event.result_reviewed", user, request, event_id, {"entry_id": entry_id})
        return view

    @router.post("/training-events/{event_id}/entries/{entry_id}/publish-result")
    async def publish(event_id: str, entry_id: str, request: Request, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        _on()
        view = await results.publish_result(db, user, event_id, entry_id, body)
        await _audit("training_event.result_published", user, request, event_id, {"entry_id": entry_id})
        return view

    return router

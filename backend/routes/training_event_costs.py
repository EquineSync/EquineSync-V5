"""Separate event cost estimates and an optional adult budget (FF-17-R006). See core/training_event_costs.py.

Every route answers 404 unless ``TRAINING_FEATURES`` names ``events``.
"""
from __future__ import annotations

from typing import Any, Dict

from fastapi import APIRouter, Body, Depends, HTTPException, Request

from core import audit, training_features
from core import training_event_costs as costs
from core import training_shared_allocations as allocations


def build_router(*, db, get_current_user) -> APIRouter:
    router = APIRouter(tags=["training-events"])

    def _on() -> None:
        if not training_features.enabled(training_features.EVENTS):
            raise HTTPException(404, "Not found")

    @router.get("/training-events/{event_id}/estimate")
    async def view(event_id: str, user=Depends(get_current_user)):
        _on()
        return await costs.estimate_view(db, user, event_id)

    @router.put("/training-events/{event_id}/estimate")
    async def set_items(event_id: str, request: Request, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        _on()
        result = await costs.set_items(db, user, event_id, body)
        await audit.record(action="training_event.estimate_set", user=user, request=request, resource_type="training_event",
                           resource_id=event_id, outcome="success", status_code=200,
                           metadata={"version": result["version"], "lines": len(result.get("items") or [])}, _db=db)
        return result

    @router.put("/training-events/{event_id}/budget")
    async def set_budget(event_id: str, request: Request, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        _on()
        result = await costs.set_budget(db, user, event_id, body)
        # The amount is private to the adult: the audit keeps who and which rider, not the number.
        await audit.record(action="training_event.budget_removed" if body.get("max_cents") is None else "training_event.budget_set", user=user, request=request, resource_type="training_event",
                           resource_id=event_id, outcome="success", status_code=200,
                           metadata={"rider_id": body.get("rider_id"), "shared": bool(body.get("share_with_trainer"))}, _db=db)
        return result

    @router.post("/training-events/{event_id}/shared-allocations/preview")
    async def preview_split(event_id: str, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        return await allocations.preview(db, user, event_id, body)

    @router.post("/training-events/{event_id}/shared-allocations/approve")
    async def approve_split(event_id: str, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        return await allocations.approve(db, user, event_id, body)

    @router.get("/training-events/{event_id}/shared-allocations/{allocation_id}")
    async def read_split(event_id: str, allocation_id: str, user=Depends(get_current_user)):
        return await allocations.read(db, user, event_id, allocation_id)

    return router

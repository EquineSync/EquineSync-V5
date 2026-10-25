"""Arrival and departure checklists (FF-12). See core/horse_stays.py.

Every route except ``capabilities`` answers 404 unless ``HLC_FEATURES`` names
``arrivals``, so an environment without the switch shows nothing new.
"""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from core import audit, hlc_features
from core import horse_stays as hs

FEATURE = "arrivals"


class StayCreateIn(BaseModel):
    horse_id: str
    kind: str = hs.ARRIVAL
    request_id: str
    expected_date: Optional[str] = None
    planned_departure_date: Optional[str] = None


class ItemUpdateIn(BaseModel):
    request_id: str
    rev: int
    status: Optional[str] = None
    reason: Optional[str] = Field(default=None, max_length=500)
    note: Optional[str] = Field(default=None, max_length=1000)
    suggested_date: Optional[str] = None


class ArrivalIn(BaseModel):
    request_id: str
    version: int
    actual_at: str
    location: str = Field(max_length=200)
    observations: Optional[str] = Field(default=None, max_length=2000)
    belongings_received: Optional[str] = Field(default=None, max_length=2000)
    received_by_user_id: Optional[str] = None


class FinishIn(BaseModel):
    request_id: str
    version: int
    outcome: str
    reason: Optional[str] = Field(default=None, max_length=500)


def build_router(*, db, get_current_user) -> APIRouter:
    router = APIRouter(tags=["horse-stays"])

    def _on() -> None:
        if not hlc_features.enabled(FEATURE):
            raise HTTPException(404, "Not found")

    async def _audit(action: str, user, request: Request, stay) -> None:
        await audit.record(action=action, user=user, request=request, resource_type="horse_stay",
                           resource_id=stay["id"], outcome="success", status_code=200,
                           metadata={"horse_id": stay.get("horse_id"), "kind": stay.get("kind"),
                                     "status": stay.get("status"), "version": stay.get("version")}, _db=db)

    @router.get("/horse-stays/capabilities")
    async def capabilities(user=Depends(get_current_user)):
        on = hlc_features.enabled(FEATURE)
        return {"available": on,
                "reason": None if on else "Arrival and departure checklists are not switched on in this environment.",
                "stages": list(hs.ALL_STAGES), "roles": list(hs.ROLES),
                "unavailable": [{"action": "departures", "reason": "Departure planning is not available yet."},
                                *hs.UNAVAILABLE]}

    @router.get("/horse-stays")
    async def list_stays(kind: Optional[str] = None, status: str = hs.OPEN, horse_id: Optional[str] = None,
                         user=Depends(get_current_user)):
        _on()
        if kind not in (None, hs.ARRIVAL, hs.DEPARTURE) or status not in (hs.OPEN, hs.CLOSED, hs.CANCELLED):
            raise HTTPException(422, "Unknown filter")
        return {"items": await hs.list_for(db, user, kind=kind, status=status, horse_id=horse_id),
                "filters": {"kind": kind, "status": status, "horse_id": horse_id}}

    @router.post("/horse-stays")
    async def create_stay(body: StayCreateIn, request: Request, user=Depends(get_current_user)):
        _on()
        stay = await hs.create(db, user, horse_id=body.horse_id, kind=body.kind,
                               request_id=hs.request_id_of(body.request_id), expected_date=body.expected_date,
                               planned_departure_date=body.planned_departure_date)
        await _audit("horse_stay.opened", user, request, stay)
        return stay

    @router.get("/horse-stays/{stay_id}")
    async def get_stay(stay_id: str, user=Depends(get_current_user)):
        _on()
        return await hs._view(db, user, stay_id)

    @router.post("/horse-stays/{stay_id}/items/{key}")
    async def update_item(stay_id: str, key: str, body: ItemUpdateIn, request: Request,
                          user=Depends(get_current_user)):
        _on()
        stay = await hs.update_item(db, user, stay_id, key, request_id=hs.request_id_of(body.request_id),
                                    rev=body.rev, status=body.status, reason=body.reason, note=body.note,
                                    suggested_date=body.suggested_date)
        await _audit("horse_stay.item_updated", user, request, stay)
        return stay

    @router.post("/horse-stays/{stay_id}/arrival")
    async def record_arrival(stay_id: str, body: ArrivalIn, request: Request, user=Depends(get_current_user)):
        _on()
        stay = await hs.record_arrival(
            db, user, stay_id, request_id=hs.request_id_of(body.request_id), version=body.version,
            actual_at=body.actual_at, location=body.location, observations=body.observations,
            belongings_received=body.belongings_received, received_by_user_id=body.received_by_user_id)
        await _audit("horse_stay.arrival_recorded", user, request, stay)
        return stay

    @router.post("/horse-stays/{stay_id}/finish")
    async def finish_stay(stay_id: str, body: FinishIn, request: Request, user=Depends(get_current_user)):
        _on()
        stay = await hs.finish(db, user, stay_id, request_id=hs.request_id_of(body.request_id),
                               version=body.version, outcome=body.outcome, reason=body.reason)
        await _audit("horse_stay." + body.outcome, user, request, stay)
        return stay

    return router

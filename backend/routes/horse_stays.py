"""Arrival and departure checklists (FF-12). See core/horse_stays.py.

Every route except ``capabilities`` answers 404 unless ``HLC_FEATURES`` names
``arrivals``, so an environment without the switch shows nothing new.
"""
from __future__ import annotations

from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from core import audit, hlc_features
from core import horse_stays as hs
from core.tenancy import read_only_refusal

FEATURE = "arrivals"


class StayCreateIn(BaseModel):
    horse_id: str
    kind: str = hs.ARRIVAL
    request_id: str
    expected_date: Optional[str] = None
    planned_departure_date: Optional[str] = None
    # departures
    departure_type: Optional[str] = None
    planned_date: Optional[str] = None
    destination: Optional[str] = Field(default=None, max_length=200)
    notice_reference: Optional[str] = Field(default=None, max_length=300)
    transfer_id: Optional[str] = None
    # FF-46-R007: the engagement a service ending ends, {kind, id}; checked in core, honoured only with
    # HLC_FEATURES=service_ending_links.
    engagement: Optional[Any] = None


class PlanIn(BaseModel):
    request_id: str
    version: int
    planned_date: Optional[str] = None
    departure_type: Optional[str] = None
    destination: Optional[str] = Field(default=None, max_length=200)
    notice_reference: Optional[str] = Field(default=None, max_length=300)


class DepartureIn(BaseModel):
    request_id: str
    actual_at: str
    location: Optional[str] = Field(default=None, max_length=200)
    departed_with: Optional[str] = Field(default=None, max_length=200)
    belongings_sent: Optional[str] = Field(default=None, max_length=2000)
    records_handed: Optional[str] = None


class ObligationIn(BaseModel):
    request_id: str
    kind: str
    description: str = Field(max_length=500)
    responsible_role: str


class ObligationUpdateIn(BaseModel):
    request_id: str
    rev: int
    status: str
    disposition: Optional[str] = Field(default=None, max_length=1000)
    reason: Optional[str] = Field(default=None, max_length=500)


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


class CorrectionIn(BaseModel):
    request_id: str
    version: int
    reason: str = Field(max_length=500)
    actual_at: Optional[str] = None
    location: Optional[str] = Field(default=None, max_length=200)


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
                "departure_types": list(hs.DEPARTURE_TYPES), "obligation_kinds": list(hs.OBLIGATION_KINDS),
                "unavailable": list(hs.UNAVAILABLE)}

    @router.get("/horse-stays")
    async def list_stays(kind: Optional[str] = None, status: str = hs.OPEN, horse_id: Optional[str] = None,
                         user=Depends(get_current_user)):
        _on()
        if kind not in (None, hs.ARRIVAL, hs.DEPARTURE) or status not in (hs.OPEN, hs.CLOSED, hs.CANCELLED):
            raise HTTPException(422, "Unknown filter")
        return {"items": await hs.list_for(db, user, kind=kind, status=status, horse_id=horse_id),
                "filters": {"kind": kind, "status": status, "horse_id": horse_id}}

    async def _only_a_horse_leaving(user, case_or_none, *, planned=None) -> None:
        """FF-07-R007: a read-only barn still plans, records and closes a horse physically leaving, and nothing else."""
        leaving = planned if case_or_none is None else (case_or_none.get("kind") == hs.DEPARTURE
                                                        and case_or_none.get("departure_type") == hs.PHYSICAL)
        refusal = None if leaving else await read_only_refusal(db, user)   # dunning's, or a lapsed free period's
        if refusal is not None:
            raise refusal

    async def _case(user, stay_id: str):
        from core.tenancy import resolve_barn_id
        return await db[hs.COLLECTION].find_one({"id": stay_id, "barn_id": resolve_barn_id(user)},
                                                {"_id": 0, "kind": 1, "departure_type": 1}) or {}

    @router.post("/horse-stays")
    async def create_stay(body: StayCreateIn, request: Request, user=Depends(get_current_user)):
        _on()
        await _only_a_horse_leaving(user, None, planned=body.kind == hs.DEPARTURE and body.departure_type == hs.PHYSICAL)
        departure = {"departure_type": body.departure_type, "planned_date": body.planned_date,
                     "destination": body.destination, "notice_reference": body.notice_reference,
                     "transfer_id": body.transfer_id, "engagement": body.engagement} if body.kind == hs.DEPARTURE else None
        stay = await hs.create(db, user, horse_id=body.horse_id, kind=body.kind,
                               request_id=hs.request_id_of(body.request_id), expected_date=body.expected_date,
                               planned_departure_date=body.planned_departure_date, departure=departure)
        # A provider gets back only their own read (FF-46-R007 S3), so the record names the horse from the request.
        await _audit("horse_stay.opened", user, request, {"horse_id": body.horse_id, "kind": body.kind, **stay})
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

    @router.post("/horse-stays/{stay_id}/plan")
    async def change_plan(stay_id: str, body: PlanIn, request: Request, user=Depends(get_current_user)):
        _on()
        stay = await hs.change_plan(db, user, stay_id, request_id=hs.request_id_of(body.request_id),
                                    version=body.version, planned_date=body.planned_date,
                                    departure_type=body.departure_type, destination=body.destination,
                                    notice_reference=body.notice_reference)
        await _audit("horse_stay.plan_changed", user, request, stay)
        return stay

    @router.post("/horse-stays/{stay_id}/departure")
    async def record_departure(stay_id: str, body: DepartureIn, request: Request, user=Depends(get_current_user)):
        _on()
        await _only_a_horse_leaving(user, await _case(user, stay_id))
        stay = await hs.record_departure(
            db, user, stay_id, request_id=hs.request_id_of(body.request_id), actual_at=body.actual_at,
            location=body.location, departed_with=body.departed_with, belongings_sent=body.belongings_sent,
            records_handed=body.records_handed)
        await _audit("horse_stay.departure_recorded", user, request, stay)
        return stay

    @router.post("/horse-stays/{stay_id}/obligations")
    async def add_obligation(stay_id: str, body: ObligationIn, request: Request, user=Depends(get_current_user)):
        _on()
        stay = await hs.add_obligation(db, user, stay_id, request_id=hs.request_id_of(body.request_id),
                                       kind=body.kind, description=body.description,
                                       responsible_role=body.responsible_role)
        await _audit("horse_stay.obligation_added", user, request, stay)
        return stay

    @router.post("/horse-stays/{stay_id}/obligations/{obligation_id}")
    async def update_obligation(stay_id: str, obligation_id: str, body: ObligationUpdateIn, request: Request,
                                user=Depends(get_current_user)):
        _on()
        stay = await hs.update_obligation(db, user, stay_id, obligation_id,
                                          request_id=hs.request_id_of(body.request_id), rev=body.rev,
                                          status=body.status, disposition=body.disposition, reason=body.reason)
        await _audit("horse_stay.obligation_updated", user, request, stay)
        return stay

    @router.post("/horse-stays/{stay_id}/corrections")
    async def correct_event(stay_id: str, body: CorrectionIn, request: Request, user=Depends(get_current_user)):
        _on()
        stay = await hs.correct_event(db, user, stay_id, request_id=hs.request_id_of(body.request_id),
                                      version=body.version, actual_at=body.actual_at, location=body.location,
                                      reason=body.reason)
        await _audit("horse_stay.corrected", user, request, stay)
        return stay

    @router.post("/horse-stays/{stay_id}/finish")
    async def finish_stay(stay_id: str, body: FinishIn, request: Request, user=Depends(get_current_user)):
        _on()
        case = await _case(user, stay_id)
        # Cancelling any departure is allowed too: a show trip planned earlier would otherwise hold the horse, as a
        # barn has one open departure per horse.
        if not (body.outcome == "cancelled" and case.get("kind") == hs.DEPARTURE):
            await _only_a_horse_leaving(user, case)
        stay = await hs.finish(db, user, stay_id, request_id=hs.request_id_of(body.request_id),
                               version=body.version, outcome=body.outcome, reason=body.reason)
        await _audit("horse_stay." + body.outcome, user, request, stay)
        return stay

    return router

"""routes/planned_rides.py — a lessee's planned rides on a leased horse (FF-07-R002 slice R).

Dormant: every route answers 404 unless ``HLC_FEATURES`` names ``planned_rides``. The rules live in
core/planned_rides.py.

* ``GET /horses/{horse_id}/planned-rides`` — the owner and barn management see every planned ride; a lessee their own.
* ``POST /horses/{horse_id}/planned-rides`` — the lessee (or barn management on their behalf) plans a ride.
* ``POST /horses/{horse_id}/planned-rides/{ride_id}/cancel`` — cancel a planned ride.
* ``POST /horses/{horse_id}/planned-rides/{ride_id}/outcome`` — whether the ride happened.
* ``GET /horses/{horse_id}/planned-rides/exercise`` — each lease's exercise minimum against the rides ridden.
"""
from __future__ import annotations

from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from core import leasee_grants as grants
from core import planned_rides as rides
from core.horse_scope import horse_read_filter


class PlannedRideIn(BaseModel):
    start_time: str = Field(..., min_length=10, max_length=40)
    duration_min: Optional[int] = None
    note: Optional[str] = Field(default=None, max_length=500)
    rider_user_id: Optional[str] = Field(default=None, max_length=64)
    request_id: Optional[str] = Field(default=None, min_length=6, max_length=128)


class OutcomeIn(BaseModel):
    ridden: bool


def build_router(*, db, get_current_user) -> APIRouter:
    router = APIRouter(tags=["planned-rides"])

    def _on() -> None:
        if not rides.enabled():
            raise HTTPException(404, "Not found")

    async def _horse(horse_id: str, user: Dict[str, Any]) -> Dict[str, Any]:
        horse = await db.horses.find_one(horse_read_filter(user, {"id": horse_id}), {"_id": 0})
        if not horse:
            raise HTTPException(404, "Horse not found")
        return horse

    async def _ride(horse: Dict[str, Any], ride_id: str) -> Dict[str, Any]:
        ride = await db[rides.COLLECTION].find_one({"id": ride_id, "horse_id": horse["id"],
                                                    "barn_id": horse.get("barn_id")}, {"_id": 0})
        if not ride:
            raise HTTPException(404, "Planned ride not found")
        return ride

    @router.get("/horses/{horse_id}/planned-rides")
    async def list_planned_rides(horse_id: str, user=Depends(get_current_user)):
        _on()
        horse = await _horse(horse_id, user)
        owner = await grants.acts_as_owner(db, user, horse)
        from core.provider_lessee_reads import is_active_lessee
        from core.tenancy import resolve_barn_id
        me = await db.users.find_one({"id": user.get("id")}, {"_id": 0}) or user
        manages = grants.has_oversight(user) and resolve_barn_id(user) == horse.get("barn_id")
        lessee = await is_active_lessee(db, me, horse)
        items = await rides.rides_for(db, actor=user, horse=horse, owner=owner)
        # Only the owner, barn management, the lessee, or someone with rides of their own reads the rides; anyone
        # else would see an empty list that looks complete.
        if not (owner or manages or lessee or items):
            raise HTTPException(403, "Planned rides are for the horse's owner, its lessee, and barn management.")
        # The panel books as the viewer, so only the lessee plans here (management books for a lessee via the API).
        return {"horse_id": horse_id, "items": items, "count": len(items), "can_plan": bool(lessee),
                "viewer_manages": manages}

    @router.post("/horses/{horse_id}/planned-rides")
    async def plan_ride(horse_id: str, body: PlannedRideIn, user=Depends(get_current_user)):
        _on()
        horse = await _horse(horse_id, user)
        result = await rides.book(db, actor=user, horse=horse, rider_user_id=body.rider_user_id,
                                  start_time=body.start_time, duration_min=body.duration_min, note=body.note,
                                  request_id=body.request_id)
        return {"ok": True, **result}

    @router.post("/horses/{horse_id}/planned-rides/{ride_id}/cancel")
    async def cancel_ride(horse_id: str, ride_id: str, user=Depends(get_current_user)):
        _on()
        horse = await _horse(horse_id, user)
        return {"ok": True, "ride": await rides.cancel(db, actor=user, horse=horse, ride=await _ride(horse, ride_id))}

    @router.post("/horses/{horse_id}/planned-rides/{ride_id}/outcome")
    async def ride_outcome(horse_id: str, ride_id: str, body: OutcomeIn, user=Depends(get_current_user)):
        _on()
        horse = await _horse(horse_id, user)
        return {"ok": True, "ride": await rides.record_outcome(db, actor=user, horse=horse,
                                                               ride=await _ride(horse, ride_id), ridden=body.ridden)}

    @router.get("/horses/{horse_id}/planned-rides/exercise")
    async def lease_exercise(horse_id: str, user=Depends(get_current_user)):
        """FF-07-R002: each lease's exercise minimum against the rides recorded ridden (the owner sees it)."""
        _on()
        horse = await _horse(horse_id, user)
        from core import lease_exercise
        from core.tenancy import resolve_barn_id
        everyone = (await grants.reads_as_owner(db, user, horse)
                    or (grants.has_oversight(user) and resolve_barn_id(user) == horse.get("barn_id")))
        if not everyone:
            from core.provider_lessee_reads import is_active_lessee
            me = await db.users.find_one({"id": user.get("id")}, {"_id": 0}) or user
            if not await is_active_lessee(db, me, horse):
                raise HTTPException(403, "The exercise minimum is for the horse's owner, its lessee, and barn management.")
        items = await lease_exercise.summary(db, horse=horse, viewer_id=user.get("id"), everyone=everyone)
        return {"horse_id": horse_id, "items": items}

    return router

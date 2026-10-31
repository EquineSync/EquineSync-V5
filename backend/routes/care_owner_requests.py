"""Typed owner care requests (FF-11-R002). See core/care_owner_requests.py.

Mounted only when ``CARE_OWNER_REQUESTS_ENABLED`` is true for the
environment. The horse's owner side submits and checks its requests; barn
management and trainers read every request on the horse.
"""
from __future__ import annotations

from fastapi import APIRouter, Body, Depends, Request

from core import audit
from core import care_owner_requests as requests_
from core.tenancy import resolve_barn_id


def build_router(*, db, get_current_user) -> APIRouter:
    router = APIRouter(tags=["care-owner-requests"])

    @router.post("/horses/{horse_id}/care-requests")
    async def submit(horse_id: str, request: Request, body: dict = Body(...), user=Depends(get_current_user)):
        barn_id = resolve_barn_id(user)
        result = await requests_.submit(db, user=user, barn_id=barn_id, horse_id=horse_id, body=body)
        if not result["replayed"]:
            row = result["request"]
            await audit.record(action="care.owner_request.submitted", user=user, barn_id=barn_id, request=request,
                               resource_type="care_owner_request", resource_id=row["id"],
                               metadata={"horse_id": horse_id, "category": row["category"]}, _db=db)
        return result

    @router.get("/horses/{horse_id}/care-requests")
    async def list_requests(horse_id: str, user=Depends(get_current_user)):
        return {"items": await requests_.list_for(db, user=user, barn_id=resolve_barn_id(user), horse_id=horse_id)}

    @router.get("/horses/{horse_id}/care-requests/services")
    async def services(horse_id: str, user=Depends(get_current_user)):
        return {"items": await requests_.offered_services(db, user=user, barn_id=resolve_barn_id(user),
                                                          horse_id=horse_id)}

    @router.get("/horses/{horse_id}/care-requests/receipts/{request_id}")
    async def receipt(horse_id: str, request_id: str, user=Depends(get_current_user)):
        return await requests_.receipt(db, user=user, barn_id=resolve_barn_id(user), horse_id=horse_id,
                                       request_id=request_id)

    return router

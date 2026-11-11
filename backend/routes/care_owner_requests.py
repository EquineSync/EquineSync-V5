"""Typed owner care requests (FF-11-R002). See core/care_owner_requests.py.

Mounted only when ``CARE_OWNER_REQUESTS_ENABLED`` is true for the
environment. The horse's owner side submits, checks and withdraws its
requests; barn management, and the trainer assigned to the horse, read
every request on it and cancel one with a reason, and draft and send messages about a request to
the person who asked (FF-11-R007/R008). The owner side starting a message
is held (core/care_owner_requests.py).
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
                               metadata={"horse_id": horse_id, "category": row["category"],
                                         **({"requested_as": row["requested_as"]} if row.get("requested_as") else {})},
                               _db=db)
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

    @router.post("/horses/{horse_id}/care-requests/{rid}/withdraw")
    async def withdraw(horse_id: str, rid: str, request: Request, user=Depends(get_current_user)):
        barn_id = resolve_barn_id(user)
        result = await requests_.withdraw(db, user=user, barn_id=barn_id, horse_id=horse_id, rid=rid)
        if not result["replayed"]:
            await audit.record(action="care.owner_request.withdrawn", user=user, barn_id=barn_id, request=request,
                               resource_type="care_owner_request", resource_id=rid, metadata={"horse_id": horse_id},
                               _db=db)
        return result

    @router.post("/horses/{horse_id}/care-requests/{rid}/cancel")
    async def cancel(horse_id: str, rid: str, request: Request, body: dict = Body(...), user=Depends(get_current_user)):
        barn_id = resolve_barn_id(user)
        result = await requests_.cancel(db, user=user, barn_id=barn_id, horse_id=horse_id, rid=rid, body=body)
        if not result["replayed"]:
            await audit.record(action="care.owner_request.cancelled", user=user, barn_id=barn_id, request=request,
                               resource_type="care_owner_request", resource_id=rid, metadata={"horse_id": horse_id},
                               _db=db)
        return result

    @router.post("/horses/{horse_id}/care-requests/{rid}/end-review")
    async def end_review(horse_id: str, rid: str, request: Request, body: dict = Body(...),
                         user=Depends(get_current_user)):
        barn_id = resolve_barn_id(user)
        result = await requests_.record_end_review(db, user=user, barn_id=barn_id, horse_id=horse_id, rid=rid,
                                                   body=body)
        if not result["replayed"]:
            await audit.record(action="care.owner_request.end_reviewed", user=user, barn_id=barn_id, request=request,
                               resource_type="care_owner_request", resource_id=rid,
                               metadata={"horse_id": horse_id, "outcome": body.get("outcome")}, _db=db)
        return result

    @router.get("/care-requests/review-required")
    async def review_required(user=Depends(get_current_user)):
        return {"items": await requests_.review_required_for(db, user=user, barn_id=resolve_barn_id(user))}

    @router.get("/horses/{horse_id}/care-requests/{rid}/messages")
    async def messages(horse_id: str, rid: str, user=Depends(get_current_user)):
        return {"items": await requests_.messages_for(db, user=user, barn_id=resolve_barn_id(user),
                                                      horse_id=horse_id, rid=rid)}

    @router.get("/horses/{horse_id}/care-requests/{rid}/messages/draft")
    async def message_draft(horse_id: str, rid: str, user=Depends(get_current_user)):
        return await requests_.message_draft(db, user=user, barn_id=resolve_barn_id(user), horse_id=horse_id, rid=rid)

    @router.post("/horses/{horse_id}/care-requests/{rid}/messages")
    async def send_message(horse_id: str, rid: str, request: Request, body: dict = Body(...),
                           user=Depends(get_current_user)):
        return await requests_.send_message(db, user=user, barn_id=resolve_barn_id(user), horse_id=horse_id,
                                            rid=rid, body=body, request=request)

    return router

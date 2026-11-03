"""Trainer-published lesson openings and standing commitments (FF-15-R001). See core/lesson_openings.py.

Every route answers 404 unless ``TRAINING_FEATURES`` names ``lessons``.
"""
from __future__ import annotations

from typing import Any, Dict

from fastapi import APIRouter, Body, Depends, HTTPException, Request

from core import audit, training_features
from core import lesson_openings as lo


def build_router(*, db, get_current_user, operations_router=None) -> APIRouter:
    """``operations_router``: the operations router, whose lesson booking an approval uses (core/lesson_booking_writer.py)."""
    router = APIRouter(tags=["lesson openings"])

    def _on() -> None:
        if not training_features.enabled(training_features.LESSONS):
            raise HTTPException(404, "Not found")

    async def _audit(action: str, user, request: Request, resource_id: str, metadata: Dict[str, Any]) -> None:
        kind = "lesson_request" if action.startswith("lesson_request.") else "lesson_opening"
        await audit.record(action=action, user=user, request=request, resource_type=kind, resource_id=resource_id,
                           outcome="success", status_code=200, metadata=metadata, _db=db)

    @router.get("/lesson-openings")
    async def staff_list(user=Depends(get_current_user)):
        _on()
        return await lo.staff_list(db, user)

    @router.post("/lesson-openings")
    async def create(request: Request, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        _on()
        view = await lo.create_opening(db, user, body)
        await _audit("lesson_opening.published", user, request, view["id"], {"trainer_user_id": view["trainer_user_id"]})
        return view

    @router.patch("/lesson-openings/{opening_id}")
    async def change(opening_id: str, request: Request, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        _on()
        view = await lo.change_opening(db, user, opening_id, body)
        await _audit("lesson_opening.changed", user, request, opening_id, {"fields": sorted(k for k in body if k not in ("request_id", "version"))})
        return view

    @router.post("/lesson-openings/{opening_id}/commitments")
    async def commit(opening_id: str, request: Request, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        _on()
        view = await lo.commit(db, user, opening_id, body)
        await _audit("lesson_opening.standing_committed", user, request, opening_id, {"rider_id": body.get("rider_id")})
        return view

    @router.post("/lesson-standing-commitments/{commitment_id}/end")
    async def end(commitment_id: str, request: Request, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        _on()
        view = await lo.end_commitment(db, user, commitment_id, body)
        await _audit("lesson_opening.standing_ended", user, request, view["id"], {"commitment_id": commitment_id})
        return view

    # FF-15-R002: requests in approval mode and extra-lesson requests. Only an approval books a lesson (FF-15-R010 3b).
    @router.post("/my-lessons/booking-requests")
    async def ask(request: Request, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        from core import lesson_booking_requests as lbr
        _on()
        view = await lbr.ask(db, user, body)
        await _audit("lesson_request.made", user, request, view["id"], {"kind": view["kind"], "outside_limits": view["outside_limits"]})
        return view

    @router.get("/my-lessons/booking-requests")
    async def my_requests(user=Depends(get_current_user)):
        from core import lesson_booking_requests as lbr
        _on()
        return await lbr.family_list(db, user)

    @router.post("/my-lessons/booking-requests/{booking_request_id}/withdraw")
    async def withdraw(booking_request_id: str, request: Request, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        from core import lesson_booking_requests as lbr
        _on()
        view = await lbr.withdraw(db, user, booking_request_id, body)
        await _audit("lesson_request.withdrawn", user, request, booking_request_id, {})
        return view

    @router.get("/lesson-booking-requests")
    async def staff_requests(status: str = "pending", user=Depends(get_current_user)):
        from core import lesson_booking_requests as lbr
        _on()
        return await lbr.staff_list(db, user, status)

    @router.post("/lesson-booking-requests/{booking_request_id}/decision")
    async def decide(booking_request_id: str, request: Request, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        from core import lesson_booking_requests as lbr
        _on()
        view = await lbr.decide(db, user, booking_request_id, body, request=request, operations_router=operations_router)
        await _audit("lesson_request.decided", user, request, booking_request_id, {"status": view["status"], "lesson_id": view.get("lesson_id")})
        return view

    @router.get("/my-lessons/find-a-time")
    async def find(days: int = 14, user=Depends(get_current_user)):
        _on()
        return await lo.find(db, user, days)

    return router

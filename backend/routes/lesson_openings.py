"""Trainer-published lesson openings and standing commitments (FF-15-R001). See core/lesson_openings.py.

Every route answers 404 unless ``TRAINING_FEATURES`` names ``lessons``.
"""
from __future__ import annotations

from typing import Any, Dict, Optional

from fastapi import APIRouter, Body, Depends, HTTPException, Request, Response

from core import audit, training_features
from core.permissions import require_capability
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
    async def staff_list(response: Response, user=Depends(get_current_user)):
        response.headers.update({"Cache-Control": "private, no-store", "Vary": "Authorization, X-Active-Barn"})
        _on()
        return await lo.staff_list(db, user)

    @router.get("/lesson-openings/{opening_id}/roster")
    async def group_roster(opening_id: str, date: str, response: Response, user=Depends(get_current_user)):
        from core import lesson_group_roster
        response.headers.update({"Cache-Control": "private, no-store", "Vary": "Authorization, X-Active-Barn"})
        return await lesson_group_roster.roster(db, user, opening_id, date)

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
        if "capacity" in body and view.get("group"):
            from core import lesson_group_vacancies
            from core.tenancy import resolve_barn_id
            await lesson_group_vacancies.after_increase(db, operations_router, resolve_barn_id(user), opening_id, body["request_id"])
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

    # Family discovery and enrollment return only the family's own rider IDs. Participant names require a booked place.
    @router.get("/my-lessons/group-lessons")
    async def group_dates(response: Response, days: int = 14, user=Depends(get_current_user)):
        from core import lesson_group_bookings
        response.headers.update({"Cache-Control": "private, no-store", "Vary": "Authorization, X-Active-Barn"})
        _on()
        return await lesson_group_bookings.family_dates(db, user, days)

    @router.get("/my-lessons/group-lessons/{opening_id}/participants")
    async def group_participants(opening_id: str, date: str, rider_id: str, response: Response, user=Depends(get_current_user)):
        from core import lesson_group_family
        headers = {"Cache-Control": "private, no-store", "Vary": "Authorization, X-Active-Barn"}
        try:
            view = await lesson_group_family.participants(db, user, opening_id, date, rider_id)
        except HTTPException as refused:
            refused.headers = {**(refused.headers or {}), **headers}
            raise
        response.headers.update(headers)
        return view

    @router.get("/horses/{horse_id}/group-lessons")
    async def horse_group_lessons(horse_id: str, response: Response, before: Optional[str] = None,
                                  user=Depends(get_current_user)):
        """A horse's owner side and its current lessee read the group lessons the horse is in, with the other horses
        (core/lesson_group_horses). Never a rider's name."""
        from core import lesson_group_horses
        headers = {"Cache-Control": "private, no-store", "Vary": "Authorization, X-Active-Barn"}
        try:
            view = await lesson_group_horses.group_lessons(db, user, horse_id, before)
        except HTTPException as refused:
            refused.headers = {**(refused.headers or {}), **headers}
            raise
        response.headers.update(headers)
        return view

    @router.post("/my-lessons/group-lessons/join")
    async def join_group(request: Request, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        from core import lesson_group_bookings
        _on()
        # The lesson, completed receipt and success audit are recorded by the same booking transaction.
        return await lesson_group_bookings.join(db, user, body, request=request, operations_router=operations_router)

    @router.get("/my-lessons/group-lessons/waitlist")
    async def my_group_waitlist(response: Response, user=Depends(get_current_user)):
        from core import lesson_group_waitlist
        response.headers.update({"Cache-Control": "private, no-store", "Vary": "Authorization, X-Active-Barn"})
        return await lesson_group_waitlist.family_entries(db, user)

    @router.post("/my-lessons/group-lessons/waitlist")
    async def enroll_group_waitlist(request: Request, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        from core import lesson_group_waitlist
        return await lesson_group_waitlist.enroll(db, user, body, request=request)

    @router.post("/my-lessons/group-lessons/waitlist/{entry_id}/withdraw")
    async def leave_group_waitlist(entry_id: str, request: Request, body: Dict[str, Any] = Body(...),
                                  user=Depends(get_current_user)):
        from core import lesson_group_waitlist
        return await lesson_group_waitlist.withdraw(db, user, entry_id, body, request=request)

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

    # FF-15-R005/R006 screens (lead, 16 Nov 2026): a screen that newly exposes a live API is new behaviour, so the
    # Lessons page asks here first. The APIs themselves (POST /lessons/{id}/actuals, GET /horses/{id}/lesson-impact)
    # are unchanged and still answer under ``lessons`` alone.
    # Offered to exactly whom the two APIs answer, by their own two checks: the training:write capability as a route
    # dependency (require_capability), which a barn owner or a family lacks (lead's reviewer, 17 Nov), then barn staff,
    # since the capability can be delegated (independent review, 17 Nov).
    @router.get("/lesson-review-screens", dependencies=[Depends(require_capability("training:write", get_current_user))])
    async def lesson_review_screens(user=Depends(get_current_user)):
        from core import barn_scope
        _on()
        if not training_features.enabled(training_features.LESSON_REVIEW_SCREENS):
            raise HTTPException(404, "Not found")
        barn_scope.require_barn_staff(user, "Permission denied")
        return {"enabled": True}

    # FF-15-R004: Select a lesson horse (QR-115/117), behind TRAINING_FEATURES naming lesson_horse_choice as well.
    def _choice_on() -> None:
        _on()
        if not training_features.enabled(training_features.LESSON_HORSE_CHOICE):
            raise HTTPException(404, "Not found")

    @router.get("/lesson-horse-choices/{rider_id}")
    async def horse_choices(rider_id: str, user=Depends(get_current_user)):
        from core import lesson_horse_choice
        _choice_on()
        return await lesson_horse_choice.trainer_read(db, user, rider_id)

    @router.put("/lesson-horse-choices/{rider_id}")
    async def set_horse_choices(rider_id: str, request: Request, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        from core import lesson_horse_choice
        _choice_on()
        view = await lesson_horse_choice.trainer_set(db, user, rider_id, body)
        await audit.record(action="lesson_horse_choice.set", user=user, request=request, resource_type="rider",
                           resource_id=view["rider_id"], outcome="success", status_code=200,
                           metadata={"enabled": view["enabled"], "horse_count": len(view["horse_ids"])}, _db=db)
        return view

    @router.get("/my-lessons/horse-choices")
    async def my_horse_choices(rider_id: str, trainer_user_id: Optional[str] = None, opening_id: Optional[str] = None,
                               user=Depends(get_current_user)):
        from core import lesson_horse_choice
        _choice_on()
        return await lesson_horse_choice.family_read(db, user, rider_id, trainer_user_id, opening_id)

    @router.get("/my-lessons/find-a-time")
    async def find(days: int = 14, user=Depends(get_current_user)):
        _on()
        return await lo.find(db, user, days)

    return router

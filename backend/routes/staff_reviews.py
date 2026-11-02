"""Staff job-performance reviews (FF-22-R010). See core/staff_reviews.py.

Every route except ``capabilities`` answers 404 unless ``FACILITY_FEATURES``
names ``staff_reviews``. Audit rows carry ids only, never ratings or comments.
"""
from __future__ import annotations

from typing import Any, Dict, Optional

from fastapi import APIRouter, Body, Depends, HTTPException, Request

from core import audit
from core import staff_reviews as sr
from core.tenancy import resolve_barn_id


def build_router(*, db, get_current_user) -> APIRouter:
    router = APIRouter(tags=["staff-reviews"])
    root = "/staff-reviews"

    def _require_on() -> None:
        if not sr.enabled():
            raise HTTPException(404, "Not found")

    async def _audit(action: str, user, request: Request, review: Dict[str, Any], **extra) -> None:
        await audit.record(action=action, user=user, request=request, barn_id=resolve_barn_id(user),
                           resource_type="staff_review", resource_id=review["id"], outcome="success", status_code=200,
                           metadata={"subject_user_id": review.get("subject_user_id"),
                                     "supersedes": review.get("supersedes"), **extra}, _db=db)

    @router.get(f"{root}/capabilities")
    async def capabilities(user=Depends(get_current_user)):
        return await sr.capabilities(db, resolve_barn_id(user), user)

    @router.get(f"{root}/staff")
    async def staff(user=Depends(get_current_user)):
        _require_on()
        return {"staff": await sr.staff(db, resolve_barn_id(user), user)}

    @router.get(f"{root}/supervisors")
    async def lines(user=Depends(get_current_user)):
        _require_on()
        return await sr.lines(db, resolve_barn_id(user), user)

    @router.put(f"{root}/supervisors/{{staff_user_id}}")
    async def set_line(staff_user_id: str, request: Request, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        _require_on()
        line = await sr.set_line(db, resolve_barn_id(user), user, staff_user_id, body)
        await audit.record(action="staff_supervisor.set", user=user, request=request, barn_id=resolve_barn_id(user),
                           resource_type="user", resource_id=line["user_id"], outcome="success", status_code=200,
                           metadata={"supervisor_user_id": line["supervisor_user_id"],
                                     "previous_supervisor_user_id": line["previous_supervisor_user_id"]}, _db=db)
        return line

    @router.get(f"{root}/mine")
    async def mine(user=Depends(get_current_user)):
        _require_on()
        return {"reviews": await sr.mine(db, resolve_barn_id(user), user)}

    @router.get(root)
    async def list_reviews(subject_user_id: Optional[str] = None, user=Depends(get_current_user)):
        _require_on()
        return {"reviews": await sr.list_reviews(db, resolve_barn_id(user), user, subject_user_id)}

    @router.post(root)
    async def create(request: Request, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        _require_on()
        review = await sr.create(db, resolve_barn_id(user), user, body)
        await _audit("staff_review.drafted", user, request, review)
        return review

    @router.put(f"{root}/{{review_id}}")
    async def update(review_id: str, request: Request, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        _require_on()
        review = await sr.update(db, resolve_barn_id(user), user, review_id, body)
        await _audit("staff_review.edited", user, request, review)
        return review

    @router.post(f"{root}/{{review_id}}/share")
    async def share(review_id: str, request: Request, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        _require_on()
        review = await sr.share(db, resolve_barn_id(user), user, review_id, body)
        await _audit("staff_review.shared", user, request, review)
        return review

    @router.post(f"{root}/{{review_id}}/visibility")
    async def visibility(review_id: str, request: Request, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        """A superior decides whether the person reviewed sees this shared review (founder, 2 Nov)."""
        _require_on()
        review = await sr.set_visibility(db, resolve_barn_id(user), user, review_id, body)
        await _audit("staff_review.visibility_changed", user, request, review, visible=review["visible_to_employee"])
        return review

    @router.post(f"{root}/{{review_id}}/discard")
    async def discard(review_id: str, request: Request, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        _require_on()
        result = await sr.discard(db, resolve_barn_id(user), user, review_id, body)
        await _audit("staff_review.discarded", user, request, result)
        return result

    return router

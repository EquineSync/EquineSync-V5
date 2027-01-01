"""Review of a changed care instruction (FF-08-R005). See core/care_instruction_reviews.py.

Mounted only when ``CARE_INSTRUCTION_REVIEWS_ENABLED`` is true for the environment. A barn worker lists what they
have to review (their open needs, and every horse an unread urgent change holds them on) and reviews the current
version, one horse at a time or several routine changes together (``review-selected``, FF-09-R007); barn
management or a trainer reads a horse's review status. Reviews are audited, one row per horse reviewed.
"""
from __future__ import annotations

from fastapi import APIRouter, Body, Depends, Request

from core import audit
from core import care_instruction_reviews as cir
from core.tenancy import resolve_barn_id


def build_router(*, db, get_current_user) -> APIRouter:
    router = APIRouter(tags=["care-instruction-reviews"])

    @router.get("/care/instruction-reviews/mine")
    async def mine(user=Depends(get_current_user)):
        return await cir.mine(db, user, resolve_barn_id(user))

    @router.get("/care/instruction-reviews/horses/{horse_id}")
    async def horse_status(horse_id: str, user=Depends(get_current_user)):
        return await cir.horse_status(db, user, resolve_barn_id(user), horse_id)

    @router.post("/care/instruction-reviews/horses/{horse_id}/review")
    async def review(horse_id: str, request: Request, body: dict = Body(...), user=Depends(get_current_user)):
        barn_id = resolve_barn_id(user)
        result = await cir.review(db, user, barn_id, horse_id, (body or {}).get("version"))
        if not result["replayed"]:
            await audit.record(action="care.instruction_review.reviewed", user=user, barn_id=barn_id,
                               request=request, resource_type="horse", resource_id=horse_id,
                               metadata={"version": result["review"]["version"]}, _db=db)
        return result

    @router.post("/care/instruction-reviews/review-selected")
    async def review_selected(request: Request, body: dict = Body(...), user=Depends(get_current_user)):
        """FF-09-R007: routine changes reviewed together. Each item has its own answer and, when it is reviewed now
        (not a replay), its own audit row, the same row a single review writes."""
        barn_id = resolve_barn_id(user)

        async def audited(item):
            await audit.record(action="care.instruction_review.reviewed", user=user, barn_id=barn_id,
                               request=request, resource_type="horse", resource_id=item["horse_id"],
                               metadata={"version": item["review"]["version"], "selected": True}, _db=db)
        return await cir.review_selected(db, user, barn_id, (body or {}).get("items"), on_reviewed=audited)

    return router

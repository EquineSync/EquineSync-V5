"""Trainers see their clients' tack and recommend tack (founder B7, phase 2). See core/tack_recommendations.py.

Every route except ``capabilities`` answers 404 unless ``FACILITY_FEATURES``
names ``tack_recommendations`` and ``owner_tack``.
"""
from __future__ import annotations

from typing import Any, Dict

from fastapi import APIRouter, Body, Depends, HTTPException, Request

from core import audit
from core import tack_recommendations as tr


def build_router(*, db, get_current_user) -> APIRouter:
    router = APIRouter(tags=["tack-recommendations"])
    root = "/tack-recommendations"

    def _require_on() -> None:
        if not tr.enabled():
            raise HTTPException(404, "Not found")

    @router.get(f"{root}/capabilities")
    async def capabilities(user=Depends(get_current_user)):
        on = tr.enabled()
        from core import barn_scope
        from core import guardian_lists
        return {"enabled": on, "may_advise": on and (barn_scope.is_barn_management(user) or tr._role(user) == "trainer"),
                # Founder B7-5: a minor reads recommendations; their verified guardian answers them.
                "read_only": on and await guardian_lists.is_minor(db, user)}

    @router.get(f"{root}/client-tack")
    async def client_tack(horse_id: str, user=Depends(get_current_user)):
        _require_on()
        return await tr.client_tack(db, user, horse_id)

    @router.get(root)
    async def recommendations(sent: bool = False, user=Depends(get_current_user)):
        _require_on()
        return await tr.list_for(db, user, sent)

    @router.post(root)
    async def recommend(request: Request, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        _require_on()
        row = await tr.recommend(db, user, body, request)
        if not row["replayed"] or row.get("resolved"):  # a first send, or an unknown outcome now known
            await audit.record(action="tack_recommendation.sent", user=user, request=request, resource_type="tack_recommendation",
                               resource_id=row["id"], outcome="success", status_code=200,
                               metadata={"horse_id": row["horse_id"], "notice": (row.get("notice") or {}).get("outcome"),
                                         "has_link": bool(row.get("purchase_url"))}, _db=db)
        return row

    @router.post(f"{root}/{{rec_id}}/decision")
    async def decide(rec_id: str, request: Request, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        _require_on()
        row = await tr.decide(db, user, rec_id, body)
        if not row.get("changed"):
            return row  # the same answer again: nothing to audit
        await audit.record(action=f"tack_recommendation.{row['status']}", user=user, request=request,
                           resource_type="tack_recommendation", resource_id=rec_id, outcome="success", status_code=200,
                           metadata={"owner_tack_item_id": row.get("owner_tack_item_id")}, _db=db)
        return row

    return router

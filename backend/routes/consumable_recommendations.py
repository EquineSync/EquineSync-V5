"""Recurring consumables: recommendations and the owner's Recurring orders (founder B7, phase 4).
See core/consumable_recommendations.py.

Every route except ``capabilities`` answers 404 unless ``FACILITY_FEATURES``
names ``consumable_recommendations``. On the Recurring orders routes ``for_user_id``
(founder B7-5): a verified guardian reads and manages a minor's list; a minor reads
their own (core/guardian_lists.py).
"""
from __future__ import annotations

from typing import Any, Dict, Optional

from fastapi import APIRouter, Body, Depends, HTTPException, Request

from core import audit
from core import consumable_recommendations as cr
from core import guardian_lists


def build_router(*, db, get_current_user) -> APIRouter:
    router = APIRouter(tags=["consumable-recommendations"])
    root = "/consumable-recommendations"
    orders = "/recurring-orders"

    def _require_on() -> None:
        if not cr.enabled():
            raise HTTPException(404, "Not found")

    @router.get(f"{root}/capabilities")
    async def capabilities(user=Depends(get_current_user)):
        on = cr.enabled()
        from core import barn_scope
        from core import care_item_instructions as cip
        # care_instructions: whether Care records the instructions that travel with a recommendation (B7-4).
        return {"enabled": on, "may_advise": on and cr.may_advise(user), "kinds": list(cr.KINDS),
                "care_instructions": on and cip.enabled(), "may_confirm_medication": on and barn_scope.is_barn_lead(user),
                "read_only": on and await guardian_lists.is_minor(db, user),
                "managed_minors": await guardian_lists.minors_for(db, user) if on else []}

    @router.get(f"{root}/owners")
    async def owners(horse_id: str, user=Depends(get_current_user)):
        _require_on()
        return await cr.owners(db, user, horse_id)

    @router.get(root)
    async def recommendations(sent: bool = False, horse_id: Optional[str] = None, user=Depends(get_current_user)):
        _require_on()
        return await cr.list_for(db, user, sent, horse_id=horse_id)

    @router.post(root)
    async def recommend(request: Request, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        _require_on()
        row = await cr.recommend(db, user, body, request)
        if not row["replayed"] or row.get("resolved"):  # a first send, or an unknown outcome now known
            await audit.record(action="consumable_recommendation.sent", user=user, request=request,
                               resource_type="consumable_recommendation", resource_id=row["id"], outcome="success",
                               status_code=200, metadata={"horse_id": row["horse_id"], "kind": row["kind"],
                                                          "notice": (row.get("notice") or {}).get("outcome"),
                                                          "has_link": bool(row.get("purchase_url"))}, _db=db)
        return row

    @router.post(f"{root}/{{rec_id}}/decision")
    async def decide(rec_id: str, request: Request, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        _require_on()
        row = await cr.decide(db, user, rec_id, body)
        if not row.get("changed"):
            return row  # the same answer again: nothing to audit
        await audit.record(action=f"consumable_recommendation.{row['status']}", user=user, request=request,
                           resource_type="consumable_recommendation", resource_id=rec_id, outcome="success", status_code=200,
                           metadata={"recurring_order_id": row.get("recurring_order_id")}, _db=db)
        return row

    @router.post(f"{root}/{{rec_id}}/delivered")
    async def delivered(rec_id: str, request: Request, user=Depends(get_current_user)):
        _require_on()
        row = await cr.confirm_delivered(db, user, rec_id, request)
        if row.get("changed"):
            lead = bool(row.get("lead_confirmed_by")) and (row["lead_confirmed_by"] or {}).get("id") == user.get("id")
            await audit.record(action="consumable_recommendation.medication_confirmed" if lead else "consumable_recommendation.delivered",
                               user=user, request=request, resource_type="consumable_recommendation", resource_id=rec_id,
                               outcome="success", status_code=200,
                               metadata={"kind": row.get("kind"), "care_state": (row.get("care") or {}).get("state")}, _db=db)
        return row

    @router.get(orders)
    async def my_orders(for_user_id: Optional[str] = None, user=Depends(get_current_user)):
        _require_on()
        return await cr.list_orders(db, await guardian_lists.list_owner(db, user, for_user_id, write=False))

    @router.post(orders)
    async def add_order(body: Dict[str, Any] = Body(...), for_user_id: Optional[str] = None, user=Depends(get_current_user)):
        _require_on()
        return await cr.create_order(db, await guardian_lists.list_owner(db, user, for_user_id, write=True), body)

    @router.patch(f"{orders}/{{order_id}}")
    async def change_order(order_id: str, body: Dict[str, Any] = Body(...), for_user_id: Optional[str] = None,
                           user=Depends(get_current_user)):
        _require_on()
        return await cr.update_order(db, await guardian_lists.list_owner(db, user, for_user_id, write=True), order_id, body)

    @router.post(f"{orders}/{{order_id}}/archive")
    async def archive_order(order_id: str, body: Dict[str, Any] = Body(...), for_user_id: Optional[str] = None,
                            user=Depends(get_current_user)):
        _require_on()
        return await cr.archive_order(db, await guardian_lists.list_owner(db, user, for_user_id, write=True), order_id, body)

    return router

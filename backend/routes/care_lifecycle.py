"""G1 WS-E care routes: missed care, stall rest (ES-FEAT-CARE-017, -007)."""
from __future__ import annotations

from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from core import audit
from core import care_lifecycle as cl
from core import delegation
from core.horse_scope import fenced_horse_ids, horse_read_filter
from core.leasee_grants import is_owner_of
from core.provider_lessee_reads import is_active_lessee
from core.permissions import require_capability
from core.tenancy import barn_filter, resolve_barn_id

# Who reads missed care and stall rest: the barn's staff, and (C75, founder 3 Nov 2026) its owner, who acknowledges
# misses and manages stall rest.
STAFF = {"admin", "barn_owner", "barn_manager", "trainer", "groom", "working_student"}


class AcknowledgeMissIn(BaseModel):
    reason: str
    action_taken: str


class StallRestIn(BaseModel):
    reason: str
    review_date: Optional[str] = None
    turnout: str = "none"
    hand_walk_minutes: Optional[int] = None
    restrictions_notes: Optional[str] = None
    started_at: Optional[str] = None


class EndStallRestIn(BaseModel):
    reason: str
    outcome: str = "returned_to_work"  # returned_to_work | to_rehab


def build_router(*, db, get_current_user, tenant_id: str) -> APIRouter:
    router = APIRouter(tags=["care-lifecycle"])

    async def _unfenced(field: str, user: Dict[str, Any]) -> Dict[str, Any]:
        """FD-27: a barn-wide care read leaves out the horses whose owner removed the reader."""
        fenced = await fenced_horse_ids(db, user)
        return {field: {"$nin": fenced}} if fenced else {}

    async def _horse_for_reader(horse_id: str, user: Dict[str, Any]) -> Dict[str, Any]:
        """Staff in the barn, or the horse's own owner; anyone else 404s."""
        horse = await db.horses.find_one(horse_read_filter(user, {"id": horse_id}), {"_id": 0})
        if not horse:
            raise HTTPException(404, "Horse not found")
        role = (user.get("role") or "").strip().lower()
        # FF-07-R004: a lessee reads through the lease, so an expired one stops at its end.
        if role in STAFF or is_owner_of(user, horse) or await is_active_lessee(db, user, horse):
            return horse
        from core.care_item_instructions import guardian_of_minor_owner  # founder C104: a minor's guardian reads as the owner
        if await guardian_of_minor_owner(db, user, horse, horse.get("barn_id") or "", known_only=True):
            return horse
        raise HTTPException(404, "Horse not found")

    @router.get("/care/missed")
    async def list_missed_care(include_acknowledged: bool = False, user=Depends(get_current_user)):
        if (user.get("role") or "").strip().lower() not in STAFF:
            raise HTTPException(403, "Staff only")
        return {"misses": await cl.list_misses(db, resolve_barn_id(user), include_acknowledged=include_acknowledged,
                                               fenced_horse_ids=await fenced_horse_ids(db, user))}

    @router.post(
        "/care/missed/{miss_id}/acknowledge",
        dependencies=[Depends(require_capability("care:acknowledge_miss", get_current_user))],
    )
    async def acknowledge_missed_care(miss_id: str, body: AcknowledgeMissIn, request: Request, user=Depends(get_current_user)):
        miss = await db.care_misses.find_one(barn_filter(user, {"id": miss_id, **await _unfenced("horse_ids", user)}), {"_id": 0})
        if not miss:
            raise HTTPException(404, "Missed-care record not found")
        # #1780: the delegator's reach too, for every horse the miss names
        await delegation.require_for_horse_ids(db, user, "care:acknowledge_miss", miss.get("horse_ids"))
        if miss.get("acknowledged_at"):
            raise HTTPException(409, "Already acknowledged")
        if not (body.reason or "").strip() or not (body.action_taken or "").strip():
            raise HTTPException(422, "Say why it was missed and what was done about it")
        out = await cl.acknowledge_miss(db, miss, user, reason=body.reason.strip(), action_taken=body.action_taken.strip())
        await audit.record(action="care.miss_acknowledged", user=user, request=request, resource_type="care_miss", resource_id=miss_id,
                           outcome="success", status_code=200, metadata={"task_id": miss.get("task_id"), "category": miss.get("category")}, _db=db)
        return out

    @router.post("/care/missed/sweep", dependencies=[Depends(require_capability("care:acknowledge_miss", get_current_user))])
    async def run_sweep_now(user=Depends(get_current_user)):
        """The loop runs this every fifteen minutes for every barn; barn management may run it now for its own."""
        return {"stamped": await cl.sweep_missed_care(db, tenant_id=tenant_id, barn_id=resolve_barn_id(user))}

    STALL_START_THEN = "start stall rest there"

    async def _instruction_review(horse, user, source, result, order_id, reason):
        """FF-08-R005: starting or ending stall rest changes what the horse's workers do, so it is a material
        change to review. Off, the result is returned as before."""
        from core import care_instruction_reviews as cir  # read when used: harnesses stub core modules
        if not cir.enabled() or not isinstance(result, dict):
            return result
        review = await cir.after_write(db, horse=horse, actor=user, source=source, source_id=order_id,
                                       paths=["stall_rest"], reason=reason)
        return {**result, "instruction_review": review} if review is not None else result

    @router.get("/care/stall-rest")
    async def list_stall_rest(user=Depends(get_current_user)):
        if (user.get("role") or "").strip().lower() not in STAFF:
            raise HTTPException(403, "Staff only")
        rows = await db.stall_rest_orders.find(barn_filter(user, {"ended_at": None, **await _unfenced("horse_id", user)}),
                                               {"_id": 0}).sort("started_at", -1).to_list(500)
        return {"orders": rows}

    @router.get("/horses/{horse_id}/stall-rest")
    async def read_stall_rest(horse_id: str, user=Depends(get_current_user)):
        horse = await _horse_for_reader(horse_id, user)
        history = await db.stall_rest_orders.find({"horse_id": horse["id"]}, {"_id": 0}).sort("started_at", -1).to_list(100)
        current = next((o for o in history if not o.get("ended_at")), None)
        return {"horse_id": horse["id"], "status": horse.get("status"), "current": current, "history": [o for o in history if o.get("ended_at")]}

    @router.post(
        "/horses/{horse_id}/stall-rest",
        dependencies=[Depends(require_capability("stall_rest:manage", get_current_user))],
    )
    async def start_stall_rest(horse_id: str, body: StallRestIn, request: Request, user=Depends(get_current_user)):
        horse = await db.horses.find_one(horse_read_filter(user, {"id": horse_id}), {"_id": 0})
        if not horse:
            raise HTTPException(404, "Horse not found")
        await delegation.require_for_horse(db, user, "stall_rest:manage", horse)  # #1780: the delegator's reach too
        from core.horse_scope import refuse_merged   # FF-06-R005: a new order is a new fact on a merged profile
        await refuse_merged(db, user, horse, then=STALL_START_THEN)
        if not (body.reason or "").strip():
            raise HTTPException(422, "A stall-rest order needs its reason")
        if body.turnout not in cl.STALL_REST_TURNOUT:
            raise HTTPException(422, "Turnout under stall rest is none, hand_walk or small_paddock")
        if body.turnout == "hand_walk" and not (body.hand_walk_minutes and body.hand_walk_minutes > 0):
            raise HTTPException(422, "Hand walking needs the minutes per day")
        if await cl.current_stall_rest(db, horse_id):
            raise HTTPException(409, "This horse is already on stall rest; end that order first")
        order = await cl.start_stall_rest(db, horse, user, reason=body.reason.strip(), review_date=body.review_date, turnout=body.turnout,
                                          hand_walk_minutes=body.hand_walk_minutes, restrictions_notes=body.restrictions_notes, started_at=body.started_at)
        await audit.record(action="stall_rest.started", user=user, request=request, resource_type="horse", resource_id=horse_id,
                           outcome="success", status_code=200, metadata={"order_id": order["id"], "turnout": body.turnout, "review_date": body.review_date}, _db=db)
        return await _instruction_review(horse, user, "stall_rest_started", order, order["id"], body.reason.strip())

    @router.post(
        "/horses/{horse_id}/stall-rest/end",
        dependencies=[Depends(require_capability("stall_rest:manage", get_current_user))],
    )
    async def end_stall_rest(horse_id: str, body: EndStallRestIn, request: Request, user=Depends(get_current_user)):
        # FF-06-R005: ending an order is an ending, so a merged profile takes it (an order left on it must still end).
        horse = await db.horses.find_one(horse_read_filter(user, {"id": horse_id}), {"_id": 0})
        if not horse:
            raise HTTPException(404, "Horse not found")
        await delegation.require_for_horse(db, user, "stall_rest:manage", horse)  # #1780: the delegator's reach too
        order = await cl.current_stall_rest(db, horse_id)
        if not order:
            raise HTTPException(409, "This horse is not on stall rest")
        if not (body.reason or "").strip():
            raise HTTPException(422, "Say why stall rest ends")
        if body.outcome not in ("returned_to_work", "to_rehab"):
            raise HTTPException(422, "Outcome is returned_to_work or to_rehab")
        out = await cl.end_stall_rest(db, horse, order, user, reason=body.reason.strip(), outcome=body.outcome)
        await audit.record(action="stall_rest.ended", user=user, request=request, resource_type="horse", resource_id=horse_id,
                           outcome="success", status_code=200, metadata={"order_id": order["id"], "outcome": body.outcome}, _db=db)
        return await _instruction_review(horse, user, "stall_rest_ended", out, order["id"], body.reason.strip())

    from core import care_editor_commands as editors
    for name in ("miss", "stall_start", "stall_end", "task_evidence"):
        editors.register_source(router, db, get_current_user, name)
    editors.bind(router, db, get_current_user, "miss", "acknowledge", acknowledge_missed_care, model=AcknowledgeMissIn, arguments={"miss_id": "subject_id"})
    editors.bind(router, db, get_current_user, "stall_start", "start", start_stall_rest, model=StallRestIn, arguments={"horse_id": "subject_id"})
    editors.bind(router, db, get_current_user, "stall_end", "end", end_stall_rest, model=EndStallRestIn, arguments={"horse_id": "subject_id"})

    return router

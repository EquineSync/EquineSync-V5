"""Care instructions from recommended purchases (FF-11-R003, B7-4). See core/care_item_instructions.py.

Mounted only when ``CARE_ITEM_INSTRUCTIONS_ENABLED`` is true for the
environment. Recommendation, purchase and delivery arrive from Facilities
through the module's calls; this router lets barn staff and the horse's owner
side read a horse's instructions, and barn management or the care lead
confirm a medication.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request

from core import audit
from core import barn_scope
from core import care_item_instructions as cii
from core.tenancy import resolve_barn_id


def build_router(*, db, get_current_user) -> APIRouter:
    router = APIRouter(tags=["care-item-instructions"])

    @router.get("/horses/{horse_id}/care-item-instructions")
    async def for_horse(horse_id: str, user=Depends(get_current_user)):
        barn_id = resolve_barn_id(user)
        horse = await db.horses.find_one({"id": horse_id, "barn_id": barn_id}, {"_id": 0})
        if not horse:
            raise HTTPException(404, "Horse not found")
        if not barn_scope.is_barn_staff(user) and not await cii.speaks_for_horse(db, user, horse, barn_id):
            raise HTTPException(404, "Horse not found")
        return {"items": await cii.for_horse(db, barn_id=barn_id, horse_id=horse_id)}

    @router.post("/care-item-instructions/{instruction_id}/confirm-medication")
    async def confirm_medication(instruction_id: str, request: Request, user=Depends(get_current_user)):
        barn_id = resolve_barn_id(user)
        result = await cii.confirm_medication(db, barn_id=barn_id, actor=user, instruction_id=instruction_id)
        if not result.get("replayed") and result.get("instruction"):
            row = result["instruction"]
            await audit.record(action="care.item_instruction.medication_confirmed", user=user, barn_id=barn_id,
                               request=request, resource_type="care_item_instruction", resource_id=row["id"],
                               metadata={"horse_id": row["horse_id"]})
        return result

    return router

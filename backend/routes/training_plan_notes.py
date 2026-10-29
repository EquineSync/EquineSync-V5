"""Trainer-chosen visibility of training plan notes to horse owners. See core/training_plan_notes.py."""
from __future__ import annotations

from typing import Any, Dict

from fastapi import APIRouter, Body, Depends, Request

from core import audit
from core import training_plan_notes as notes


def build_router(*, db, get_current_user) -> APIRouter:
    router = APIRouter(tags=["training-plans"])

    @router.put("/training-plans/{plan_id}/note-visibility")
    async def set_visibility(plan_id: str, request: Request, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        result = await notes.set_visibility(db, user, plan_id, body)
        await audit.record(action="training_plan.note_visibility_set", user=user, request=request, resource_type="training_plan",
                           resource_id=plan_id, outcome="success", status_code=200,
                           metadata={"notes_owner_visible": result["notes_owner_visible"]}, _db=db)
        return result

    return router

"""Recurrence preview (FF-21-R002). See core/care_recurrence.py.

Mounted only when ``CARE_RECURRENCE_ENABLED`` is true for the environment.
Barn management and trainers, who publish and edit recurring care tasks,
preview what a template would produce before they save it. Nothing is written.
"""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict

from core import barn_scope
from core import care_recurrence as recurrence
from core.tenancy import resolve_barn_id
from task_engine import DEFAULT_TENANT_ID, TaskEngine, TaskTemplateIn


class PreviewIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    template: TaskTemplateIn
    template_id: Optional[str] = None  # set when previewing an edit


def build_router(*, db, get_current_user, engine=None) -> APIRouter:
    router = APIRouter(tags=["care-recurrence"])
    engine = engine or TaskEngine(db)

    @router.post("/task-templates/preview")
    async def preview_template(body: PreviewIn, user=Depends(get_current_user)):
        barn_scope.require_barn_lead(user, "Barn management or a trainer publishes recurring care")
        barn_id = resolve_barn_id(user)
        existing = None
        if body.template_id:
            existing = await db.task_templates.find_one(
                {"id": body.template_id, "tenant_id": DEFAULT_TENANT_ID, "barn_id": barn_id}, {"_id": 0})
            if not existing:
                raise HTTPException(404, "Template not found")
            if "care_instruction_binding_id" in existing:
                raise HTTPException(409, "Care instruction templates require a participating revision writer")
        return await recurrence.preview(engine, db, barn_id=barn_id, body=body.template, existing=existing)

    return router

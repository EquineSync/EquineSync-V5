"""A horse's place on the barn's feed schedule (F-35-6).

GET  /horses/{id}/feed                      every meal the barn describes, and
                                            whether this horse is on it
PUT  /horses/{id}/feed/{feed_template_id}   {"on": true|false}; management or a
                                            trainer; writes the engine template
"""
from __future__ import annotations

from typing import Any, Dict

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from core import audit, barn_scope
from core import feed_schedule as fs
from core.horse_scope import horse_read_filter
from core.provider_access import is_provider_user
from core.tenancy import resolve_barn_id
from task_engine import TaskEngine


class MealSwitchIn(BaseModel):
    on: bool


def w1_assignment_input(raw):
    """Explicit new-input seam; the legacy on-only body is never promoted."""
    from core.care_instruction_versions import HayAssignmentIn
    return HayAssignmentIn.model_validate(raw)


def build_w1_router(*, db, get_current_user):
    """Deliberately unmounted pending the exact Care transport/authority binding.

    W0 has Care's A1 POST gate, independent R1 and fresh local projection. P0
    has original selectors/acknowledged claims but different recovery rules.
    Neither difference is silently activated by this domain-source increment.
    """
    from core.care_instruction_versions import require_w1_readiness, CareAssignmentHeld
    require_w1_readiness(db)
    raise CareAssignmentHeld("care_transport_and_commit_owner_unbound")


def build_router(*, db, get_current_user, analytics_track=None) -> APIRouter:
    router = APIRouter(tags=["horse-feed"])
    engine = TaskEngine(db, analytics_track)

    async def _horse(user: Dict[str, Any], horse_id: str) -> Dict[str, Any]:
        if is_provider_user(user):
            raise HTTPException(403, "The feed schedule is the barn's")
        horse = await db.horses.find_one(horse_read_filter(user, {"id": horse_id}),
                                         {"_id": 0, "id": 1, "barn_id": 1, "name": 1, "feed_plan": 1,
                                          "lifecycle_state": 1, "merged_into_horse_id": 1})   # refuse_merged reads these
        if not horse:
            raise HTTPException(404, "Horse not found")
        return horse

    @router.get("/horses/{horse_id}/feed")
    async def read_feed(horse_id: str, user=Depends(get_current_user)):
        horse = await _horse(user, horse_id)
        return await fs.horse_feed_view(db, barn_id=resolve_barn_id(user), horse=horse)

    @router.put("/horses/{horse_id}/feed/{feed_template_id}")
    async def switch_meal(horse_id: str, feed_template_id: str, body: MealSwitchIn, request: Request,
                          user=Depends(get_current_user)):
        barn_scope.require_barn_lead(user, "Barn management or a trainer put a horse on the feed schedule")
        horse = await _horse(user, horse_id)
        if body.on:   # FF-06-R005: nothing new on a merged profile (switching a meal off is an ending, let through)
            from core.horse_scope import refuse_merged
            await refuse_merged(db, user, horse, then="switch the meal on there")
        barn_id = resolve_barn_id(user)
        meal = await db.feed_templates.find_one({"id": feed_template_id, "barn_id": barn_id}, {"_id": 0})
        if not meal:
            raise HTTPException(404, "Meal not found")
        result = await fs.set_horse_meal(db, engine, user=user, barn_id=barn_id, horse=horse,
                                         feed_template=meal, on=body.on)
        if result["changed"]:
            await audit.record(
                action="horse.feed_schedule.on" if body.on else "horse.feed_schedule.off",
                user=user, request=request, resource_type="horse", resource_id=horse_id,
                metadata={"feed_template_id": feed_template_id, "meal": meal.get("meal"),
                          "task_template_id": result["task_template_id"], "materialized": result["materialized"]},
            )
        return {**result, "horse_id": horse_id, "feed_template_id": feed_template_id}

    return router

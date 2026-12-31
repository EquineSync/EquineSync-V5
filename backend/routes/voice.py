"""Read-back helpers for Siri voice actions. See core/voice_features.py.

Every route answers 404 unless ``VOICE_FEATURES`` names ``siri``. They read
only; writes go through the ordinary routes with ``X-Client-Origin: siri``.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException

from core import barn_scope, voice_features
from core.tenancy import resolve_barn_id


def build_router(*, db, get_current_user) -> APIRouter:
    async def gate():
        if not voice_features.enabled():
            raise HTTPException(404, "Not found")

    router = APIRouter(prefix="/voice", tags=["voice"], dependencies=[Depends(gate)])

    @router.get("/tasks/{task_id}/review")
    async def task_review(task_id: str, user=Depends(get_current_user)):
        """What Siri reads back before completing a task, and the binding the
        completion must carry (feed tasks are refused without it)."""
        barn_scope.require_barn_staff(user)
        from task_engine import DEFAULT_TENANT_ID
        from core.care_task_outcomes import fenced_from_task
        task = await db.tasks.find_one({"id": task_id, "tenant_id": DEFAULT_TENANT_ID,
                                        "barn_id": resolve_barn_id(user)}, {"_id": 0})
        if not task or await fenced_from_task(db, barn_id=resolve_barn_id(user), task_id=task_id, user=user):
            raise HTTPException(404, "Task not found")   # FD-27 (#2282): as an unknown id, never the feed plan
        barn_id = resolve_barn_id(user)
        horses = await db.horses.find({"barn_id": barn_id, "id": {"$in": task.get("linked_horse_ids") or []}},
                                      {"_id": 0, "id": 1, "name": 1, "barn_name": 1}).to_list(50)
        feed = task.get("category") == "feed"
        plans = await voice_features.feed_plans(db, barn_id, task) if feed else None
        return {"task_id": task["id"], "title": task.get("title"), "category": task.get("category"),
                "scheduled_at": task.get("scheduled_at"), "status": task.get("status"),
                "horses": [{"id": h["id"], "name": h.get("barn_name") or h.get("name")} for h in horses],
                "instructions": task.get("payload") or {},
                "review_required": feed,
                # Feed: each horse's current plan, the same read the Today page
                # requires. None means Siri cannot complete it; use the app.
                "current_feed_plans": plans,
                "completable_by_voice": (plans is not None) if feed else True,
                "binding": voice_features.instruction_binding(task, plans) if feed else voice_features.instruction_binding(task)}

    @router.get("/horses/{horse_id}/location")
    async def horse_location(horse_id: str, user=Depends(get_current_user)):
        """Where one horse is, by id. The board's records name horses, so the
        horse's name and barn nickname are matched; a name another horse in
        the barn shares is reported as ambiguous rather than guessed."""
        barn_scope.require_barn_staff(user)
        barn_id = resolve_barn_id(user)
        horse = await db.horses.find_one({"id": horse_id, "barn_id": barn_id, "archived_at": {"$exists": False}},
                                         {"_id": 0, "id": 1, "name": 1, "barn_name": 1})
        if not horse:
            raise HTTPException(404, "Horse not found")
        def keys(row):
            # The board matches names trimmed and case-insensitively; so must this.
            return {str(v).strip().lower() for v in (row.get("name"), row.get("barn_name")) if v and str(v).strip()}
        names = keys(horse)
        others = await db.horses.find({"barn_id": barn_id, "id": {"$ne": horse_id}, "archived_at": {"$exists": False}},
                                      {"_id": 0, "name": 1, "barn_name": 1}).to_list(5000)
        shared = sum(1 for other in others if keys(other) & names)
        from routes.backlog import _location_board_payload
        q = {"barn_id": barn_id, "archived_at": {"$exists": False}}
        stalls = await db.stall_assignments.find(q, {"_id": 0}).to_list(500)
        pastures = await db.pasture_schedules.find(q, {"_id": 0}).to_list(500)
        board = _location_board_payload(share={"enabled": True}, stalls=stalls, pastures=pastures,
                                        owner_view=False, visible_horse_names=names)
        # Stall notes stay in the app; Siri may read this aloud. With a name and
        # a different barn nickname there can be one entry per alias.
        locations = [{k: v for k, v in row.items() if k != "notes"} for row in board["horse_locations"]]
        return {"horse_id": horse_id, "name": horse.get("barn_name") or horse.get("name"),
                "ambiguous": shared > 0, "locations": locations}

    return router

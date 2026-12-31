"""Task outcome corrections (FF-21-R005, FF-09-R007). See core/care_task_outcomes.py.

Mounted only when ``CARE_TASK_OUTCOMES_ENABLED`` is true for the environment.
Barn staff read a task's correction history; the person who recorded an
outcome, barn management or a trainer appends a correction to it. A medication
task's dose follows founder C59 instead: the person who recorded it within 24
hours, or barn management, always with a reason (core/dose_corrections.py).
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Request

from core import audit
from core import barn_scope
from core import care_task_outcomes as outcomes
from core.tenancy import resolve_barn_id


def build_router(*, db, get_current_user, engine=None) -> APIRouter:
    router = APIRouter(tags=["care-task-corrections"])
    if engine is None:
        from task_engine import TaskEngine
        engine = TaskEngine(db)

    @router.post("/tasks/{task_id}/outcome-corrections")
    async def correct_outcome(task_id: str, body: outcomes.CorrectionIn, request: Request,
                              user=Depends(get_current_user)):
        barn_scope.require_barn_staff(user, "Barn staff correct care outcomes")
        barn_id = resolve_barn_id(user)
        result = await outcomes.correct(db, engine, user=user, barn_id=barn_id, task_id=task_id, body=body,
                                        is_lead=barn_scope.is_barn_lead(user))
        row = result["correction"]
        if not row.get("audited"):
            # Audited before it is marked, so a failure in between (or two
            # resends at once) repeats the entry rather than losing it. With
            # the correction record on (FF-43-R004 PR 3c), the row names the
            # record and is stored under the id the record names, so a repeat
            # stores one row. Either switch off: (None, None), as before.
            context, row_id = await outcomes.audit_link(db, row)
            await audit.record(action="care.task_outcome.corrected", user=user, barn_id=barn_id, request=request,
                               resource_type="task_completion", resource_id=row["completion_id"],
                               metadata={"task_id": task_id, "correction_id": row["id"],
                                         "before": row["before"]["outcome"], "after": row["after"]["outcome"]},
                               context=context, row_id=row_id)
            await outcomes.mark_audited(db, row["id"])
            row["audited"] = True
        return result

    @router.get("/tasks/{task_id}/outcome-corrections")
    async def list_corrections(task_id: str, user=Depends(get_current_user)):
        barn_scope.require_barn_staff(user, "Barn staff read care outcome corrections")
        barn_id = resolve_barn_id(user)
        if await outcomes.fenced_from_task(db, barn_id=barn_id, task_id=task_id, user=user):
            return {"items": [], "recorded": None}
        task = await db.tasks.find_one({"id": task_id, "barn_id": barn_id}, {"_id": 0, "id": 1})
        if not task:
            return {"items": [], "recorded": None}
        # FF-21-R005 PR 2: ``recorded`` is additive; ``items`` keeps its shape for copies of the app that read only it.
        return {"items": await outcomes.history(db, barn_id=barn_id, task_id=task_id),
                "recorded": await outcomes.recorded_for(db, barn_id=barn_id, task_id=task_id, user=user,
                                                        is_lead=barn_scope.is_barn_lead(user))}

    return router

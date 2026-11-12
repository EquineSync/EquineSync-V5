"""One day's care work in three views (FF-09-R001, FF-21-R010). See core/care_views.py.

Mounted only when ``CARE_VIEWS_ENABLED`` is true for the environment. Barn
staff read the views and keep their own last-used view.
"""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Body, Depends

from core import barn_scope
from core import care_views as views
from core.tenancy import resolve_barn_id


def build_router(*, db, get_current_user, engine=None) -> APIRouter:
    router = APIRouter(tags=["care-views"])
    if engine is None:
        from task_engine import TaskEngine
        engine = TaskEngine(db)

    @router.get("/care/views")
    async def read_views(view: Optional[str] = None, date: Optional[str] = None, user=Depends(get_current_user)):
        barn_scope.require_barn_staff(user, "Barn staff see the care views")
        from task_engine import DEFAULT_TENANT_ID
        barn_id = resolve_barn_id(user)
        chosen = view or await views.preference(db, user_id=user["id"], barn_id=barn_id) or "horse"
        return await views.build(db, engine, user=user, barn_id=barn_id, tenant_id=DEFAULT_TENANT_ID, view=chosen,
                                 date=date)

    @router.get("/care/views/preference")
    async def read_preference(user=Depends(get_current_user)):
        """The reader's last view, and a cheap sign that the views are on here (FF-09-R009: the Care link shows
        only where this answers): no day is read."""
        barn_scope.require_barn_staff(user, "Barn staff see the care views")
        return {"view": await views.preference(db, user_id=user["id"], barn_id=resolve_barn_id(user))}

    @router.put("/care/views/preference")
    async def remember_view(body: dict = Body(...), user=Depends(get_current_user)):
        barn_scope.require_barn_staff(user, "Barn staff see the care views")
        return await views.remember(db, user_id=user["id"], barn_id=resolve_barn_id(user), view=(body or {}).get("view"))

    return router

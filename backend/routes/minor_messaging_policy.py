"""Founder C47: the "Runs a training program" setting barn management keeps for
the barn's owner, managers and admins. See core/minor_sender_policy.py.
Always on (a safety rule). The audit row carries ids and the before and after
values only."""
from __future__ import annotations

from typing import Any, Dict

from fastapi import APIRouter, Body, Depends, Request

from core import audit
from core import minor_sender_policy as policy
from core.tenancy import resolve_barn_id


def build_router(*, db, get_current_user) -> APIRouter:
    router = APIRouter(tags=["minor-messaging-policy"])
    root = "/staff/training-program-runners"

    @router.get(root)
    async def list_runners(user=Depends(get_current_user)):
        return await policy.list_people(db, resolve_barn_id(user), user)

    @router.put(f"{root}/{{person_user_id}}")
    async def set_runner(person_user_id: str, request: Request, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        barn_id = resolve_barn_id(user)
        result = await policy.set_on(db, barn_id, user, person_user_id, body)
        await audit.record(action="staff.training_program_runner_set", user=user, request=request, barn_id=barn_id,
                           resource_type="user", resource_id=person_user_id, outcome="success", status_code=200,
                           metadata={"on": result["on"], "previous": result["previous"], "set_by_role": result["set_by_role"]},
                           _db=db)
        return result

    return router

"""Founder C47 readiness: the "Runs a training program" setting barn management
keeps for the barn's owner, managers and admins (core/minor_sender_policy.py),
and the riders with no age on file that management, trainers and guardians are
asked to record (core/missing_ages.py).

  GET /staff/training-program-runners               barn management
  PUT /staff/training-program-runners/{user_id}     the owner; an admin for managers
  GET /me/ages-to-record                            management, trainers, guardians
  PUT /me/ages-to-record/{kind}/{target_id}         fills a missing age only
  PUT /me/ages-to-record/student_profile/{id}/under-13
                                                    the "under 13" band, no date; 404 unless IDENTITY_FEATURES
                                                    names under_13_guardian_profiles (founder, 9 Nov 2026)

All 404 unless ``COMMS_FEATURES`` names ``minor_sender_policy_setup`` or
``minor_sender_policy``. Audit rows carry ids and statuses only, never a date."""
from __future__ import annotations

from typing import Any, Dict

from fastapi import APIRouter, Body, Depends, HTTPException, Request
from pydantic import BaseModel

from core import audit
from core import missing_ages
from core import minor_sender_policy as policy
from core.minor_safety import under_13_guardian_profiles_enabled
from core.tenancy import resolve_barn_id


class BirthdateIn(BaseModel):
    birthdate: str


def _require_open() -> None:
    if not policy.setup_open():
        raise HTTPException(404, "Not found")


def build_router(*, db, get_current_user) -> APIRouter:
    router = APIRouter(tags=["minor-messaging-policy"])
    root = "/staff/training-program-runners"

    @router.get(root)
    async def list_runners(user=Depends(get_current_user)):
        _require_open()
        return await policy.list_people(db, resolve_barn_id(user), user)

    @router.put(f"{root}/{{person_user_id}}")
    async def set_runner(person_user_id: str, request: Request, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        _require_open()
        barn_id = resolve_barn_id(user)
        result = await policy.set_on(db, barn_id, user, person_user_id, body)
        await audit.record(action="staff.training_program_runner_set", user=user, request=request, barn_id=barn_id,
                           resource_type="user", resource_id=person_user_id, outcome="success", status_code=200,
                           metadata={"on": result["on"], "previous": result["previous"], "set_by_role": result["set_by_role"]},
                           _db=db)
        return result

    @router.get("/me/ages-to-record")
    async def ages_to_record(user=Depends(get_current_user)):
        _require_open()
        return await missing_ages.ages_to_record(db, resolve_barn_id(user), user)

    @router.put("/me/ages-to-record/{kind}/{target_id}")
    async def record_age(kind: str, target_id: str, body: BirthdateIn, request: Request, user=Depends(get_current_user)):
        _require_open()
        barn_id = resolve_barn_id(user)
        result = await missing_ages.record_age(db, barn_id, user, kind=kind, target_id=target_id, birthdate=body.birthdate)
        await audit.record(action="account.birthdate_recorded", user=user, request=request, barn_id=barn_id,
                           resource_type="student_profile" if kind == missing_ages.KIND_STUDENT_PROFILE else "user",
                           resource_id=target_id, outcome="success", status_code=200,
                           metadata={"minor_status": result["minor_status"], "source": result["source"],
                                     **({"accounts_filled": result["accounts_filled"]} if result.get("accounts_filled") else {})}, _db=db)
        return {"ok": True, "minor_status": result["minor_status"]}

    @router.put("/me/ages-to-record/{kind}/{target_id}/under-13")
    async def record_under_13(kind: str, target_id: str, request: Request, user=Depends(get_current_user)):
        _require_open()
        if not under_13_guardian_profiles_enabled():
            raise HTTPException(404, "Not found")
        barn_id = resolve_barn_id(user)
        result = await missing_ages.record_age(db, barn_id, user, kind=kind, target_id=target_id,
                                               band=missing_ages.UNDER_13_BAND)
        await audit.record(action="account.birthdate_recorded", user=user, request=request, barn_id=barn_id,
                           resource_type="student_profile", resource_id=target_id, outcome="success", status_code=200,
                           metadata={"minor_status": result["minor_status"], "source": result["source"],
                                     **({"accounts_filled": result["accounts_filled"]} if result.get("accounts_filled") else {})}, _db=db)
        return {"ok": True, "minor_status": result["minor_status"]}

    return router

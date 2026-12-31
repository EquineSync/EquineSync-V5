"""Staff Need help and care escalation (FF-09-R006). See core/care_help.py.

Mounted only when ``CARE_NEED_HELP_ENABLED`` is true. A barn manager turns
Need help on and names its recipients; staff ask for help (when on) and
record direct contacts (always); recipients acknowledge and take
responsibility; the person who asked, the person handling it or management
closes it with what happened (FF-41-R003); coordinators see every request
with its true state.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request

from core import audit
from core import barn_scope
from core import care_help as help_
from core.provider_access import is_provider_user
from core.tenancy import resolve_barn_id


def build_router(*, db, get_current_user) -> APIRouter:
    router = APIRouter(tags=["care-help"])

    def _staff(user):
        if is_provider_user(user):
            raise HTTPException(403, "Need Help is for barn staff")
        barn_scope.require_barn_staff(user, "Barn staff ask for help")

    async def _audit(request, user, action, result, resource_type):
        if not result["replayed"]:
            row = result["record"]
            await audit.record(action=action, user=user, barn_id=row["barn_id"], request=request,
                               resource_type=resource_type, resource_id=row["id"],
                               metadata={k: row.get(k) for k in ("task_id", "horse_id", "state", "urgency", "method")
                                         if row.get(k) is not None})
        return result

    @router.get("/care-help/settings")
    async def read_settings(user=Depends(get_current_user)):
        # Never change these words, a titles sweep included: an older copy of the app, such as a tab left open across a
        # release or a phone build, matches them letter for letter to give other barn staff Need Help (lib/careHelp.js).
        barn_scope.require_barn_lead(user, "Barn management or a trainer reviews Need help")
        return await help_.status(db, resolve_barn_id(user))

    @router.put("/care-help/settings")
    async def save_settings(body: help_.SettingsIn, request: Request, user=Depends(get_current_user)):
        barn_scope.require_barn_management(user, "Only barn management turns Need Help on or off")
        barn_id = resolve_barn_id(user)
        result = await help_.save_settings(db, user=user, barn_id=barn_id, body=body)
        await audit.record(action="care.need_help.settings_saved", user=user, barn_id=barn_id, request=request,
                           resource_type="care_help_settings", resource_id=barn_id,
                           metadata={"need_help_enabled": body.need_help_enabled,
                                     "recipient_count": len(result["recipients"]),
                                     **({"emergency_number_saved": bool(result.get("emergency_phone"))}
                                        if help_.emergency_number_enabled() else {})})
        return result

    @router.post("/care-help/requests")
    async def request_help(body: help_.HelpRequestIn, request: Request, user=Depends(get_current_user)):
        _staff(user)
        barn_id = resolve_barn_id(user)
        # Only a new or replayed request can still say call now: a taken or closed one never does.
        result = await help_.with_emergency_number(db, barn_id, await help_.request_help(db, user=user, barn_id=barn_id,
                                                                                          body=body))
        return await _audit(request, user, "care.need_help.requested", result, "care_help_request")

    @router.post("/care-help/requests/{request_id}/acknowledge")
    async def acknowledge(request_id: str, request: Request, user=Depends(get_current_user)):
        _staff(user)
        result = await help_.acknowledge(db, user=user, barn_id=resolve_barn_id(user), request_id=request_id)
        return await _audit(request, user, "care.need_help.acknowledged", result, "care_help_request")

    @router.post("/care-help/requests/{request_id}/take")
    async def take(request_id: str, request: Request, user=Depends(get_current_user)):
        _staff(user)
        result = await help_.take(db, user=user, barn_id=resolve_barn_id(user), request_id=request_id)
        return await _audit(request, user, "care.need_help.taken", result, "care_help_request")

    @router.post("/care-help/requests/{request_id}/close")
    async def close(request_id: str, body: help_.CloseIn, request: Request, user=Depends(get_current_user)):
        _staff(user)
        result = await help_.close(db, user=user, barn_id=resolve_barn_id(user), request_id=request_id, body=body)
        return await _audit(request, user, "care.need_help.closed", result, "care_help_request")

    @router.get("/care-help/requests/mine")
    async def my_requests(user=Depends(get_current_user)):
        # G-078: the person who asked reads their own requests, open and closed in the last day, whatever the barn's
        # setting. The leads' list below doesn't change.
        _staff(user)
        return await help_.my_requests(db, user=user, barn_id=resolve_barn_id(user))

    @router.get("/care-help/requests")
    async def list_requests(user=Depends(get_current_user)):
        barn_scope.require_barn_lead(user, "Barn management or a trainer coordinates help requests")
        return await help_.list_requests(db, barn_id=resolve_barn_id(user))

    @router.post("/care-help/contacts")
    async def record_contact(body: help_.DirectContactIn, request: Request, user=Depends(get_current_user)):
        _staff(user)
        result = await help_.record_contact(db, user=user, barn_id=resolve_barn_id(user), body=body)
        return await _audit(request, user, "care.direct_contact.recorded", result, "care_direct_contact")

    return router

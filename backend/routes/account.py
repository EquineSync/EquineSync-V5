"""routes/account.py — self-service data export and account deletion.

Closes the PIA-identified gap logged as FD-OPS-038: before this router,
there was no account deletion, data export, or erasure mechanism anywhere in
the product. See "The EquineSync Privacy Assessment," Sections 7-8.

Two endpoints:

* ``GET  /api/account/export``            — self-service data export.
* ``POST /api/account/delete``             — self-service deletion, subject
  to the minor/guardian/barn-continuity gate in ``core.account_lifecycle``.
* ``POST /api/account/{target_user_id}/delete`` — guardian- or admin-assisted
  deletion, for the two cases self-service can't cover: a guardian
  requesting erasure of their linked minor's login, or a barn admin handling
  a deletion request the account holder can't or didn't self-serve.
"""
from __future__ import annotations

from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from auth_security import revoke_all_user_refresh_tokens
from core import audit
from core.account_lifecycle import (
    anonymize_and_deactivate_user,
    deletion_gate,
    export_user_data,
    find_linked_minor_profile,
)
from core.permissions import require
from core.tenancy import resolve_barn_id


class AccountDeleteBody(BaseModel):
    reason: Optional[str] = None
    confirm: bool = False


def _require_confirm(body: AccountDeleteBody) -> None:
    if not body.confirm:
        raise HTTPException(422, "Set confirm=true to proceed — this permanently deactivates the account.")


async def _is_active_guardian_of(db, guardian_user_id: str, target_user: Dict[str, Any]) -> bool:
    profile = await find_linked_minor_profile(db, target_user)
    if not profile or not profile.get("id"):
        return False
    link = await db.guardian_links.find_one(
        {
            "student_profile_id": profile["id"],
            "guardian_user_id": guardian_user_id,
            "status": "active",
        },
        {"_id": 0, "id": 1},
    )
    return bool(link)


def build_router(*, db, get_current_user) -> APIRouter:
    router = APIRouter(tags=["account"])

    @router.get("/account/export")
    async def export_my_data(request: Request, user=Depends(get_current_user)):
        data = await export_user_data(db, user)
        await audit.record(
            action="account.export_requested",
            user=user,
            request=request,
            resource_type="user",
            resource_id=user["id"],
        )
        return data

    @router.post("/account/delete")
    async def delete_my_account(
        body: AccountDeleteBody, request: Request, user=Depends(get_current_user)
    ):
        _require_confirm(body)
        gate = await deletion_gate(db, user)
        if gate["decision"] != "allow":
            await audit.record(
                action="account.deletion_blocked",
                user=user,
                request=request,
                resource_type="user",
                resource_id=user["id"],
                outcome="denied",
                metadata={"reason_code": gate["reason_code"]},
            )
            raise HTTPException(409, {"code": gate["reason_code"], "message": gate["message"]})

        result = await anonymize_and_deactivate_user(db, user, performed_by=user, reason=body.reason)
        await revoke_all_user_refresh_tokens(db, user["id"])
        await audit.record(
            action="account.deletion_completed",
            user=user,
            request=request,
            resource_type="user",
            resource_id=user["id"],
            metadata={"initiated_by": "self", "reason": body.reason},
        )
        return {"ok": True, **result}

    @router.post("/account/{target_user_id}/delete")
    async def delete_other_account(
        target_user_id: str,
        body: AccountDeleteBody,
        request: Request,
        user=Depends(get_current_user),
    ):
        _require_confirm(body)
        target = await db.users.find_one({"id": target_user_id}, {"_id": 0})
        if not target or resolve_barn_id(target) != resolve_barn_id(user):
            raise HTTPException(404, "User not found")

        acting_as_guardian = await _is_active_guardian_of(db, user["id"], target)
        if not acting_as_guardian:
            # Not the minor's own guardian — this must be a barn-admin-assisted
            # deletion instead. `require` raises 403 for anyone without the
            # capability, same gate every other admin-only route in this
            # codebase uses.
            require(user, "barn:manage")

        gate = await deletion_gate(db, target)
        # A guardian or admin performing this on the account holder's behalf is
        # exactly what clears the "minor requires guardian action" block — that
        # is the whole point of this endpoint. The sole-guardian and
        # sole-barn-admin continuity protections are NOT overridable here:
        # they protect a *different* account (the other minor, or the rest of
        # the barn), not the one being deleted, and stay hard blocks either way.
        if gate["decision"] != "allow" and gate["reason_code"] != "minor_requires_guardian_action":
            await audit.record(
                action="account.deletion_blocked",
                user=user,
                request=request,
                resource_type="user",
                resource_id=target_user_id,
                outcome="denied",
                metadata={"reason_code": gate["reason_code"], "initiated_by": user["id"]},
            )
            raise HTTPException(409, {"code": gate["reason_code"], "message": gate["message"]})

        result = await anonymize_and_deactivate_user(db, target, performed_by=user, reason=body.reason)
        await revoke_all_user_refresh_tokens(db, target_user_id)
        await audit.record(
            action="account.deletion_completed",
            user=user,
            request=request,
            resource_type="user",
            resource_id=target_user_id,
            metadata={"initiated_by": user["id"], "reason": body.reason},
        )
        return {"ok": True, **result}

    return router

"""routes/birthdate_corrections.py — correcting a recorded date of birth (lead, 9 Nov 2026). See
core/birthdate_corrections.py.

404 unless IDENTITY_FEATURES names birthdate_required. Platform admins only (the default platform role set), on a
privileged session with a fresh step-up, which is checked before any read.

  POST /admin/identity/birthdate-corrections/{user_id}   {birthdate, reason, evidence_note?}
"""
from __future__ import annotations

import asyncio
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from core import audit
from core import birthdate_corrections as corrections
from core import privileged_session
from core import signup_birthdate
from core.permissions import require_platform_role

BASE = "/admin/identity/birthdate-corrections"


class CorrectionIn(BaseModel):
    birthdate: str = Field(..., min_length=8, max_length=10)
    reason: str = Field(..., min_length=1, max_length=1000)
    evidence_note: Optional[str] = Field(None, max_length=2000)


def build_router(*, db, get_current_user) -> APIRouter:
    router = APIRouter(tags=["birthdate-corrections"])

    @router.post(BASE + "/{user_id}")
    async def correct_birthdate(user_id: str, body: CorrectionIn, request: Request, user=Depends(get_current_user)):
        if not signup_birthdate.enabled():
            raise HTTPException(404, "Not found")
        require_platform_role(user)
        privileged_session.enforce_step_up(user)
        target = await db.users.find_one({"id": user_id}, {"_id": 0, "password_hash": 0})
        if not target:
            raise HTTPException(404, "Account not found")
        change = corrections.plan(target, birthdate=body.birthdate, reason=body.reason, evidence_note=body.evidence_note)
        if not await corrections.apply(db, target, change):
            raise HTTPException(409, "The date on this account changed meanwhile. Read it again and retry.")
        try:
            await audit.record_required(
                action=corrections.AUDIT_ACTION, user=user, request=request, resource_type="user",
                resource_id=user_id, outcome="success", status_code=200,
                metadata={"old_birthdate": change["old_birthdate"], "old_minor_status": change["old_status"],
                          "new_birthdate": change["birthdate"], "new_minor_status": change["minor_status"],
                          "reason": change["reason"], "evidence_note": change["evidence_note"],
                          "to_adult": change["to_adult"]})
        except (Exception, asyncio.CancelledError):
            # The reason must be on record: a correction that cannot be audited does not stand.
            await corrections.put_back(db, target, change)
            raise
        told = await corrections.tell(db, target, change)
        return {"ok": True, "user_id": user_id, "birthdate": change["birthdate"], "minor_status": change["minor_status"],
                "notified": told}

    return router

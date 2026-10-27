"""routes/break_glass.py — emergency (break-glass) access grants (FF-42-R006).
See core/break_glass.py.

All routes 404 unless ``IDENTITY_FEATURES`` names ``break_glass``. Super_admin
only, on a privileged session; opening a grant also needs a fresh step-up.

  GET  /admin/break-glass/grants                  recent grants and their reviews
  POST /admin/break-glass/grants                  open one for one barn (reason required)
  POST /admin/break-glass/grants/{id}/close       close your own grant early
  POST /admin/break-glass/grants/{id}/review      record the review (the operator may review their own)

A grant unlocks only platform assist's horse and barn views for its barn
(routes/admin_portal/assist.py); nothing writes through it.
"""
from __future__ import annotations

import asyncio
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from core import audit
from core import break_glass as bg
from core import privileged_session
from core.permissions import require_platform_role
from core.platform_assist import require_reason

BASE = "/admin/break-glass/grants"


class OpenIn(BaseModel):
    barn_id: str = Field(..., min_length=1, max_length=100)
    reason: str = Field(..., min_length=1, max_length=1000)


class ReviewIn(BaseModel):
    summary: str = Field(..., min_length=1, max_length=2000)


def build_router(*, db, get_current_user) -> APIRouter:
    router = APIRouter(tags=["break-glass"])

    def _require(user) -> None:
        if not bg.enabled():
            raise HTTPException(404, "Not found")
        require_platform_role(user, bg.OPERATOR_ROLE)

    async def _load(grant_id: str):
        row = await db[bg.COLLECTION].find_one({"id": grant_id}, {"_id": 0})
        if not row:
            raise HTTPException(404, "Grant not found")
        return row

    @router.get(BASE)
    async def list_grants(status: Optional[str] = None, user=Depends(get_current_user)):
        _require(user)
        await bg.close_expired(db)
        query = {"status": status} if status in (bg.OPEN, bg.CLOSED) else {}
        rows = await db[bg.COLLECTION].find(query, {"_id": 0}).sort("opened_at", -1).to_list(100)
        return {"items": [bg.view(r) for r in rows], "count": len(rows)}

    @router.post(BASE)
    async def open_grant(body: OpenIn, request: Request, user=Depends(get_current_user)):
        _require(user)
        privileged_session.enforce_step_up(user)
        reason = require_reason(body.reason)
        row = await bg.open_grant(db, user, barn_id=body.barn_id.strip(), reason=reason)
        try:
            await audit.record_required(action="admin.break_glass.opened", user=user, request=request,
                                        resource_type="barn", resource_id=row["barn_id"], outcome="success",
                                        status_code=200, metadata={"grant_id": row["id"], "reason": reason,
                                                                   "expires_at": row["expires_at"]})
        except (Exception, asyncio.CancelledError):
            # The grant was never usable; close it. If this fails too, the sweep
            # abandons it within PENDING_ABANDON_MINUTES. The original error stands.
            try:
                await bg.abandon_pending(db, row["id"])
            except Exception:
                bg.logger.exception("Could not close unaudited break-glass grant %s", row["id"])
            raise
        return await bg.activate_grant(db, row["id"])

    @router.post(BASE + "/{grant_id}/close")
    async def close(grant_id: str, request: Request, user=Depends(get_current_user)):
        _require(user)
        row = await _load(grant_id)
        if row.get("operator_user_id") != user.get("id"):
            raise HTTPException(403, "Only the operator who opened a grant can close it.")
        if row.get("status") == bg.PENDING:
            # Still being opened (or its opening failed): it never unlocked anything.
            won = await bg.abandon_pending(db, grant_id, reason="closed_by_operator_before_open")
            closed = bg.view(await db[bg.COLLECTION].find_one({"id": grant_id}, {"_id": 0})) if won else None
        else:
            closed = await bg.close_grant(db, row, reason="closed_by_operator")
        if closed is None:
            raise HTTPException(409, "This grant is already closed.")
        await audit.record(action="admin.break_glass.closed", user=user, request=request, resource_type="barn",
                           resource_id=row["barn_id"], metadata={"grant_id": grant_id})
        return closed

    @router.post(BASE + "/{grant_id}/review")
    async def review(grant_id: str, body: ReviewIn, request: Request, user=Depends(get_current_user)):
        _require(user)
        summary = (body.summary or "").strip()
        if len(summary) < 10:
            raise HTTPException(422, "Say what was looked at and why it was needed.")
        await bg.close_expired(db)
        result = await bg.record_review(db, await _load(grant_id), user, summary=summary)
        await audit.record(action="admin.break_glass.reviewed", user=user, request=request, resource_type="barn",
                           resource_id=result["barn_id"], metadata={"grant_id": grant_id,
                                                                    "self_review": result["operator_user_id"] == user["id"]})
        return result

    return router

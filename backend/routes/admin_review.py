"""routes/admin_review.py — Admin review queue for marketplace signups.

Trainers / barn owners / service providers self-register via /auth/signup with
role_status="pending_review". This module surfaces the queue and the
approve/reject actions to platform staff (super_admin, platform_admin,
support_admin; see _REVIEW_ROLES below). With
IDENTITY_FEATURES=platform_role_matrix on (FF-42-R001 H2), approving and
rejecting are super_admin's alone.

Approve stores role_status="active", as the portal does (FF-42-R002). Reject = soft
(role_status="rejected"); the account stays for audit/support history per the user's
explicit choice (no hard delete).
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Optional

from core.helpers import USER_SECRET_FIELDS
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from core import audit
from core.permissions import require, require_capability, require_platform_role
from core import platform_authority, privileged_session


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class RejectBody(BaseModel):
    reason: Optional[str] = None  # admin note, surfaced back to the user


# Audit X4 (2 Oct 2026): the queue lists and approves pending marketplace
# signups from every barn, and was open to any barn's admin or manager
# (barn:manage). Reviewing who may join the platform is a platform action.
# With IDENTITY_FEATURES=platform_role_matrix on (FF-42-R001 H2), approving and
# rejecting are the founder's alone; the queue's reads keep these roles.
_REVIEW_ROLES = ("super_admin", "platform_admin", "support_admin")
_SAFE_USER_PROJECTION = {"_id": 0, **{field: 0 for field in USER_SECRET_FIELDS}}


def build_router(*, db, get_current_user) -> APIRouter:
    router = APIRouter(
        prefix="/admin",
        tags=["admin-review"],
    )

    @router.get("/review-queue")
    async def list_pending(user=Depends(get_current_user)):
        """List all marketplace users awaiting verification."""
        require_platform_role(user, *_REVIEW_ROLES)
        cursor = db.users.find(
            {"role_status": "pending_review"},
            _SAFE_USER_PROJECTION,
        ).sort("created_at", -1).limit(200)
        items = await cursor.to_list(length=200)
        return {"items": items, "count": len(items)}

    @router.get("/review-queue/history")
    async def list_history(user=Depends(get_current_user)):
        """Decided users (for audit / support context): every marketplace account a review decided, here or in the
        portal (FF-42-R002), by when it was decided. That includes one stored as ``approved`` before this route
        stored ``active``."""
        require_platform_role(user, *_REVIEW_ROLES)
        cursor = db.users.find(
            {"review_decided_at": {"$exists": True, "$ne": None},
             "signup_source": "marketplace"},
            _SAFE_USER_PROJECTION,
        ).sort("review_decided_at", -1).limit(200)
        items = await cursor.to_list(length=200)
        return {"items": items, "count": len(items)}

    @router.post("/review-queue/{user_id}/approve")
    async def approve(user_id: str, request: Request, user=Depends(get_current_user)):
        require_platform_role(user, *platform_authority.roles("POST /api/admin/review-queue/{user_id}/approve",
                                                               _REVIEW_ROLES))  # FF-42-R001 H2
        privileged_session.enforce_step_up(user)  # P01-D (D-03 (4)): sensitive action, step-up
        target = await db.users.find_one({"id": user_id}, _SAFE_USER_PROJECTION)
        if not target:
            raise HTTPException(404, "User not found.")
        if target.get("role_status") != "pending_review":
            raise HTTPException(409, f"User is not pending review (current: {target.get('role_status')}).")
        # FF-42-R002: "active", as the portal's approve stores it (routes/admin_portal/users.py). The readers that check
        # a person's own row refuse any other value (core/participant_inbox.py, core/facility_invoice_tax.py,
        # core/ordinary_owner_messages.py), and "approved" was a value only this route wrote. The decision row and the
        # audit row still say "approved": that is the decision, not the status.
        update = {
            "role_status": "active",
            "review_decided_at": _now_iso(),
            "review_decided_by": user["id"],
        }
        await db.users.update_one({"id": user_id}, {"$set": update})
        # Audit trail row.
        await db.review_decisions.insert_one({
            "user_id": user_id,
            "decision": "approved",
            "decided_by": user["id"],
            "decided_at": update["review_decided_at"],
            "role": target.get("role"),
        })
        # F-30: the decision changes what an account may do; it is on the audit log.
        await audit.record(action="admin.review_queue.approved", user=user, request=request, resource_type="user", resource_id=user_id,
                           barn_id=target.get("barn_id"), outcome="success", status_code=200,
                           metadata={"role": target.get("role"), "decision": "approved"}, _db=db)
        target.update(update)
        return target

    @router.post("/review-queue/{user_id}/reject")
    async def reject(user_id: str, body: RejectBody, request: Request, user=Depends(get_current_user)):
        require_platform_role(user, *platform_authority.roles("POST /api/admin/review-queue/{user_id}/reject",
                                                               _REVIEW_ROLES))  # FF-42-R001 H2
        privileged_session.enforce_step_up(user)  # P01-D (D-03 (4)): sensitive action, step-up
        target = await db.users.find_one({"id": user_id}, _SAFE_USER_PROJECTION)
        if not target:
            raise HTTPException(404, "User not found.")
        if target.get("role_status") != "pending_review":
            raise HTTPException(409, f"User is not pending review (current: {target.get('role_status')}).")
        update = {
            "role_status": "rejected",
            "review_decided_at": _now_iso(),
            "review_decided_by": user["id"],
            "review_rejection_reason": (body.reason or "").strip() or None,
        }
        await db.users.update_one({"id": user_id}, {"$set": update})
        await db.review_decisions.insert_one({
            "user_id": user_id,
            "decision": "rejected",
            "decided_by": user["id"],
            "decided_at": update["review_decided_at"],
            "role": target.get("role"),
            "reason": update["review_rejection_reason"],
        })
        # F-30: the decision changes what an account may do; it is on the audit log.
        await audit.record(action="admin.review_queue.rejected", user=user, request=request, resource_type="user", resource_id=user_id,
                           barn_id=target.get("barn_id"), outcome="success", status_code=200,
                           metadata={"role": target.get("role"), "decision": "rejected"}, _db=db)
        target.update(update)
        return target

    return router

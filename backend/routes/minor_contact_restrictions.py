"""routes/minor_contact_restrictions.py — the guardian's stop-contact request
(FD-2026-09-20-02). A guardian records, lists and withdraws restrictions for
the students they actively guard; Barn Admins and EquineSync Admins read that
restrictions exist for their barn, without the reason. Enforcement lives in
core/minor_contact_restrictions.py and runs inside the message paths.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from core import minor_contact_restrictions as mcr
from core import privileged_session
from core.minor_safety import under_13_guardian_profiles_enabled
from core.permissions import has_platform_role

STUDENT_PROFILE_COLLECTION = "student_profiles"
ADULT_ROLES = ("admin", "barn_owner", "barn_manager", "trainer", "groom", "working_student",
               "service_provider", "veterinarian", "farrier", "horse_owner")


class RestrictionIn(BaseModel):
    student_profile_id: str = Field(..., min_length=1, max_length=120)
    scope: str = Field(..., pattern=r"^(adult|organization)$")
    adult_user_id: Optional[str] = Field(None, max_length=120)
    reason: Optional[str] = Field(None, max_length=2000)


def build_router(*, db, get_current_user, new_id) -> APIRouter:
    router = APIRouter(tags=["minor-contact-restrictions"])

    def _is_admin(user: Dict[str, Any]) -> bool:
        # P01-D (D-03): the platform branch needs a privileged session.
        return (user.get("role") in mcr.ADMIN_READ_ROLES) or (has_platform_role(user) and privileged_session.ok(user))

    async def _guardian_students(user: Dict[str, Any]) -> List[Dict[str, Any]]:
        links = await mcr.active_guardian_links_for(db, str(user.get("id") or ""))
        out = []
        for link in links:
            student = await db[STUDENT_PROFILE_COLLECTION].find_one(
                {"id": str(link.get("student_profile_id"))},
                {"_id": 0, "id": 1, "full_name": 1, "display_name": 1, "barn_id": 1, "minor_status": 1})
            if student:
                row = {"id": student["id"], "full_name": student.get("full_name") or student.get("display_name") or student["id"],
                       "barn_id": student.get("barn_id"), "minor_status": student.get("minor_status")}
                if under_13_guardian_profiles_enabled():
                    # Founder answer 13 (9 Nov 2026): the guardian sees whether the child's login is locked.
                    from core.guardian_managed_login import login_state
                    full = await db[STUDENT_PROFILE_COLLECTION].find_one({"id": student["id"]}, {"_id": 0}) or student
                    row["login_state"] = await login_state(db, full)
                out.append(row)
        return out

    async def _barn_adults(barn_ids: List[str]) -> List[Dict[str, Any]]:
        if not barn_ids:
            return []
        rows = await db.users.find(
            {"barn_id": {"$in": barn_ids}, "role": {"$in": list(ADULT_ROLES)}},
            {"_id": 0, "id": 1, "full_name": 1, "role": 1, "barn_id": 1},
        ).to_list(500)
        return [dict(r) for r in rows]

    @router.get("/minor-contact-restrictions")
    async def list_restrictions(user=Depends(get_current_user)):
        students = await _guardian_students(user)
        if students:
            rows = await mcr.list_for_guardian(db, user)
            adults = await _barn_adults(sorted({s["barn_id"] for s in students if s.get("barn_id")}))
            return {"role": "guardian", "items": rows, "students": students,
                    "adults": [a for a in adults if a["id"] != user.get("id")]}
        if _is_admin(user):
            return {"role": "admin", "items": await mcr.list_for_admin(db, user), "students": [], "adults": []}
        raise HTTPException(403, "Guardian or admin access required.")

    @router.post("/minor-contact-restrictions", status_code=201)
    async def create_restriction(body: RestrictionIn, request: Request, user=Depends(get_current_user)):
        row = await mcr.create_restriction(
            db, guardian_user=user, student_profile_id=body.student_profile_id, scope=body.scope,
            adult_user_id=body.adult_user_id, reason=body.reason, new_id=new_id, request=request,
        )
        return mcr.public_view(row, include_reason=True)

    @router.post("/minor-contact-restrictions/{restriction_id}/withdraw")
    async def withdraw_restriction(restriction_id: str, request: Request, user=Depends(get_current_user)):
        row = await mcr.withdraw_restriction(db, guardian_user=user, restriction_id=restriction_id, request=request)
        return mcr.public_view(row, include_reason=True)

    from core.access_editor_commands import register as register_access_editors
    register_access_editors(router, db, get_current_user, "minor_contact_restrictions", locals())

    return router

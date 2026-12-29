"""Paperwork matches and gaps for one member (FF-30-R012). Read-only."""
from fastapi import APIRouter, Depends, HTTPException, Response

from core import student_reach
from core.paperwork_review import review
from core.tenancy import resolve_barn_id
from routes.document_signatures import DOCUMENT_MANAGER_ROLES


def build_router(*, db, get_current_user) -> APIRouter:
    router = APIRouter(tags=["paperwork-review"])

    @router.get("/paperwork-review/{subject_user_id}")
    async def paperwork_review(subject_user_id: str, response: Response, user=Depends(get_current_user)):
        # Same managers who create document requests; nothing here is a request.
        if (user or {}).get("role") not in DOCUMENT_MANAGER_ROLES:
            raise HTTPException(status_code=403, detail="Admin/Manager only")
        response.headers["Cache-Control"] = "no-store, private"
        # One withheld from this member as a student is answered as for someone who isn't a member, whatever their role.
        hidden = await student_reach.out_of_reach(db, user.get("id"), account_id=subject_user_id)
        result = None if hidden else await review(db, barn_id=resolve_barn_id(user), subject_user_id=subject_user_id,
                                                  reader=user)
        if result is None:
            raise HTTPException(status_code=404, detail="Not a current member of this barn")
        return result

    return router

"""Standing privileges between barn members (FD-2026-10-02-43, items 6 and 8).
The rules live in core/barn_grants.py."""
from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field

from core import audit
from core import barn_grants as bg


class TrainerIn(BaseModel):
    trainer_user_id: str = Field(..., min_length=1, max_length=64)


def build_router(*, db, get_current_user) -> APIRouter:
    router = APIRouter(tags=["barn-grants"])

    async def _audit(action: str, user, request: Request, row, status_code: int = 200) -> None:
        await audit.record(action=action, user=user, request=request, resource_type="barn_privilege_grant", resource_id=row["id"],
                           outcome="success", status_code=status_code,
                           metadata={"kind": row.get("kind"), "grantor_user_id": row.get("grantor_user_id"),
                                     "grantee_user_id": row.get("grantee_user_id"), "status": row.get("status")}, _db=db)

    @router.get("/barn-grants")
    async def list_grants(user=Depends(get_current_user)):
        return await bg.list_for(db, user)

    @router.post("/barn-grants/invoice-authority", status_code=201)
    async def grant_invoice_authority(body: TrainerIn, request: Request, user=Depends(get_current_user)):
        row = await bg.grant_invoice_authority(db, user, body.trainer_user_id)
        await _audit("barn_grant.granted", user, request, row, 201)
        return row

    @router.post("/barn-grants/invoice-draft-preparation", status_code=201)
    async def grant_invoice_draft_preparation(body: TrainerIn, request: Request, user=Depends(get_current_user)):
        row = await bg.grant_invoice_draft_preparation(db, user, body.trainer_user_id)
        await _audit("barn_grant.granted", user, request, row, 201)
        return row

    @router.post("/barn-grants/lesson-cover", status_code=201)
    async def offer_lesson_cover(body: TrainerIn, request: Request, user=Depends(get_current_user)):
        row = await bg.offer_lesson_cover(db, user, body.trainer_user_id)
        await _audit("barn_grant.offered", user, request, row, 201)
        return row

    @router.post("/barn-grants/{grant_id}/accept")
    async def accept_grant(grant_id: str, request: Request, user=Depends(get_current_user)):
        row = await bg.respond(db, user, grant_id, accept=True)
        await _audit("barn_grant.accepted", user, request, row)
        return row

    @router.post("/barn-grants/{grant_id}/decline")
    async def decline_grant(grant_id: str, request: Request, user=Depends(get_current_user)):
        row = await bg.respond(db, user, grant_id, accept=False)
        await _audit("barn_grant.declined", user, request, row)
        return row

    @router.post("/barn-grants/{grant_id}/revoke")
    async def revoke_grant(grant_id: str, request: Request, user=Depends(get_current_user)):
        row = await bg.revoke(db, user, grant_id)
        await _audit("barn_grant.revoked", user, request, row)
        return row

    from core.access_editor_commands import register as register_access_editors
    register_access_editors(router, db, get_current_user, "barn_grants", locals())

    from core.care_editor_commands import register_source
    for name in ("access_guardian_selection", "access_contact_selection"):
        register_source(router, db, get_current_user, name)
    return router

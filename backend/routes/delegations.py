"""G1 WS-E identity: delegation routes (ES-FEAT-IDENTITY-012)."""
from __future__ import annotations

from typing import List, Optional

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field

from core import audit
from core import delegation as dlg


class DelegationIn(BaseModel):
    to_user_id: str = Field(..., min_length=1, max_length=64)
    capabilities: List[str]
    starts_at: Optional[str] = Field(None, max_length=40)
    ends_at: str = Field(..., max_length=40)
    reason: str = Field(..., min_length=1, max_length=1000)


class ReasonIn(BaseModel):
    reason: str = Field(..., min_length=1, max_length=1000)


def build_router(*, db, get_current_user) -> APIRouter:
    router = APIRouter(tags=["delegations"])

    @router.get("/delegations")
    async def list_delegations(user=Depends(get_current_user)):
        return await dlg.list_for(db, user)

    @router.post("/delegations", status_code=201)
    async def create_delegation(body: DelegationIn, request: Request, user=Depends(get_current_user)):
        row = await dlg.grant(db, user, to_user_id=body.to_user_id, capabilities=body.capabilities, starts_at=body.starts_at, ends_at=body.ends_at, reason=body.reason)
        await audit.record(action="delegation.granted", user=user, request=request, resource_type="delegation", resource_id=row["id"],
                           outcome="success", status_code=201, metadata={"to_user_id": body.to_user_id, "capabilities": row["capabilities"], "ends_at": row["ends_at"]}, _db=db)
        return row

    @router.post("/delegations/{delegation_id}/revoke")
    async def revoke_delegation(delegation_id: str, body: ReasonIn, request: Request, user=Depends(get_current_user)):
        row = await dlg.revoke(db, user, delegation_id, reason=body.reason)
        await audit.record(action="delegation.revoked", user=user, request=request, resource_type="delegation", resource_id=delegation_id,
                           outcome="success", status_code=200, metadata={"to_user_id": row.get("to_user_id")}, _db=db)
        return row

    from core.access_editor_commands import register as register_access_editors
    register_access_editors(router, db, get_current_user, "delegations", locals())

    return router

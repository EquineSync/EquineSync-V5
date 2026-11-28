"""G1 WS-E identity: delegation routes (ES-FEAT-IDENTITY-012)."""
from __future__ import annotations

from typing import List, Literal, Optional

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


class RespondIn(BaseModel):
    """FF-04-R004: the delegate's answer to an offer."""
    decision: Literal["accept", "decline"]
    reason: Optional[str] = Field(None, max_length=1000)


def build_router(*, db, get_current_user) -> APIRouter:
    router = APIRouter(tags=["delegations"])

    @router.get("/delegations")
    async def list_delegations(user=Depends(get_current_user)):
        return await dlg.list_for(db, user)

    @router.post("/delegations", status_code=201)
    async def create_delegation(body: DelegationIn, request: Request, user=Depends(get_current_user)):
        row = await dlg.grant(db, user, to_user_id=body.to_user_id, capabilities=body.capabilities, starts_at=body.starts_at, ends_at=body.ends_at, reason=body.reason)
        action = "delegation.offered" if row["status"] == "pending" else "delegation.granted"  # FF-04-R004
        await audit.record(action=action, user=user, request=request, resource_type="delegation", resource_id=row["id"],
                           outcome="success", status_code=201, metadata={"to_user_id": body.to_user_id, "capabilities": row["capabilities"], "ends_at": row["ends_at"]}, _db=db)
        return row

    @router.post("/delegations/{delegation_id}/revoke")
    async def revoke_delegation(delegation_id: str, body: ReasonIn, request: Request, user=Depends(get_current_user)):
        row = await dlg.revoke(db, user, delegation_id, reason=body.reason)
        await audit.record(action="delegation.revoked", user=user, request=request, resource_type="delegation", resource_id=delegation_id,
                           outcome="success", status_code=200, metadata={"to_user_id": row.get("to_user_id")}, _db=db)
        return row

    @router.post("/delegations/{delegation_id}/respond")
    async def respond_delegation(delegation_id: str, body: RespondIn, request: Request, user=Depends(get_current_user)):
        """FF-04-R004: the person an offer names accepts or declines it. With the switch off it answers 404 to a
        signed-in caller with a valid body."""
        row = await dlg.respond(db, user, delegation_id, decision=body.decision, reason=body.reason)
        await audit.record(action="delegation.accepted" if body.decision == "accept" else "delegation.declined",
                           user=user, request=request, resource_type="delegation", resource_id=delegation_id,
                           outcome="success", status_code=200,
                           metadata={"from_user_id": row.get("from_user_id"), "capabilities": row.get("capabilities")},
                           _db=db)
        return row

    from core.access_editor_commands import register as register_access_editors
    register_access_editors(router, db, get_current_user, "delegations", locals())

    return router

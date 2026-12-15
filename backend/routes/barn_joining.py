"""Create a barn or ask to join one (FD-2026-10-02-44). Rules in core/barn_joining.py."""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from core import audit
from core import barn_joining as bj
from core import paywall_gate


class CreateBarnIn(BaseModel):
    name: str = Field(..., min_length=2, max_length=120)
    facility_type: Optional[str] = Field(None, max_length=40)
    timezone: Optional[str] = Field(None, max_length=64)


class JoinRequestIn(BaseModel):
    barn_id: str = Field(..., min_length=1, max_length=64)
    message: Optional[str] = Field(None, max_length=500)


class DeclineIn(BaseModel):
    reason: Optional[str] = Field(None, max_length=500)


def build_router(*, db, get_current_user) -> APIRouter:
    router = APIRouter(tags=["barn-access"])

    @router.get("/barn-access")
    async def my_access(user=Depends(get_current_user)):
        return await bj.my_access(db, user)

    @router.get("/barn-access/barns")
    async def search_barns(q: str = "", user=Depends(get_current_user)):
        return await bj.search_barns(db, q)

    @router.post("/barn-access/create", status_code=201)
    async def create_barn(body: CreateBarnIn, request: Request, user=Depends(get_current_user)):
        # Lead, 15 Nov 2026: while the gate covers barn owners a horse owner cannot create a barn (core/paywall_gate).
        # First, so a horse owner is told this, which paying would not change, and not to add a payment method.
        refusal = paywall_gate.barn_creation_refusal(user)
        if refusal:
            raise HTTPException(status_code=403, detail=refusal)
        # Founder, 10 Nov 2026: an owner with no paid plan in force cannot leave the gate by creating a barn.
        # Slice 1b: nor while their workspace is read-only after a free period that ended unpaid; creating a barn is a
        # write. Never so with FINANCE_FEATURES lacking free_period.
        required, read_only = await paywall_gate.payment_required_and_free_period_read_only(db, user)
        if required:
            raise HTTPException(status_code=paywall_gate.STATUS_CODE, detail=paywall_gate.DETAIL)
        if read_only:
            raise paywall_gate.free_period_read_only_refusal()
        try:
            out = await bj.create_own_barn(db, user, name=body.name, facility_type=body.facility_type, timezone_name=body.timezone)
        except bj.BarnNotCreated as error:
            if bj.te.CURRENT.get():
                # Called by the registered command (this function is its callback): the command releases its own
                # receipt as not applied (core.transition_editor_commands). A 503 here would leave it pending.
                raise
            # Known not to have happened: nothing was saved, and the same request may be sent again.
            raise HTTPException(status_code=503, detail=bj.NOT_CREATED, headers={"Retry-After": "2"}) from error
        await audit.record(action="barn.created_by_signup", user=user, request=request, resource_type="barn", resource_id=out["barn"]["id"],
                           barn_id=out["barn"]["id"], outcome="success", status_code=201,
                           metadata={"from_role": user.get("role"), "to_role": out["role"]}, _db=db)
        return out

    @router.post("/barn-access/requests", status_code=201)
    async def request_to_join(body: JoinRequestIn, request: Request, user=Depends(get_current_user)):
        row = await bj.request_to_join(db, user, barn_id=body.barn_id, message=body.message)
        await audit.record(action="barn.join_request.created", user=user, request=request, resource_type="barn_join_request", resource_id=row["id"],
                           barn_id=row["barn_id"], outcome="success", status_code=201, metadata={"role": row["role"]}, _db=db)
        return {k: v for k, v in row.items() if k != "requester_email"}

    @router.post("/barn-access/requests/{request_id}/withdraw")
    async def withdraw_request(request_id: str, user=Depends(get_current_user)):
        row = await bj.withdraw(db, user, request_id)
        return {k: v for k, v in row.items() if k != "requester_email"}

    @router.get("/barn-join-requests")
    async def list_join_requests(user=Depends(get_current_user)):
        return await bj.list_for_barn(db, user)

    async def _decided(row, user, request: Request):
        await audit.record(action=f"barn.join_request.{row['status']}", user=user, request=request, resource_type="barn_join_request",
                           resource_id=row["id"], outcome="success", status_code=200,
                           metadata={"requester_user_id": row.get("user_id"), "role": row.get("role")}, _db=db)
        return row

    @router.post("/barn-join-requests/{request_id}/approve")
    async def approve_join_request(request_id: str, request: Request, user=Depends(get_current_user)):
        return await _decided(await bj.decide(db, user, request_id, approve=True), user, request)

    @router.post("/barn-join-requests/{request_id}/decline")
    async def decline_join_request(request_id: str, body: DeclineIn, request: Request, user=Depends(get_current_user)):
        return await _decided(await bj.decide(db, user, request_id, approve=False, reason=body.reason), user, request)

    from core.transition_editor_commands import register_barn
    register_barn(router, db, get_current_user, {**globals(), **locals()})
    return router

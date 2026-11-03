"""routes/show_approvals.py — the owner's approval to take a leased horse to a show (FF-07-R002 slice S).

Dormant: every route answers 404 unless ``HLC_FEATURES`` names ``show_approvals``. The rules live in
core/show_approvals.py.

* ``GET /horses/{horse_id}/show-approvals`` — the owner and barn management see every request; a lessee their own.
* ``POST /horses/{horse_id}/show-approvals`` — the lessee asks to take the horse to one show.
* ``POST /horses/{horse_id}/show-approvals/{approval_id}/decide`` — the owner approves (with the disclosure) or declines.
* ``POST /horses/{horse_id}/show-approvals/{approval_id}/revoke`` — the owner withdraws an approval.
* ``POST /horses/{horse_id}/show-approvals/{approval_id}/withdraw`` — the lessee withdraws a request or approval.
"""
from __future__ import annotations

from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from core import leasee_grants as grants
from core import lease_terms
from core import show_approvals as approvals
from core.horse_scope import horse_read_filter


class ShowRequestIn(BaseModel):
    event_id: Optional[str] = Field(default=None, max_length=64)
    name: Optional[str] = Field(default=None, max_length=200)
    starts_on: Optional[str] = Field(default=None, max_length=10)
    ends_on: Optional[str] = Field(default=None, max_length=10)
    location: Optional[str] = Field(default=None, max_length=300)
    note: Optional[str] = Field(default=None, max_length=500)
    request_id: Optional[str] = Field(default=None, min_length=6, max_length=128)


class DecideIn(BaseModel):
    approve: bool
    agree_disclosure: Optional[bool] = None
    contact_kind: Optional[str] = Field(default=None, max_length=10)
    reason: Optional[str] = Field(default=None, max_length=500)


class ReasonIn(BaseModel):
    reason: Optional[str] = Field(default=None, max_length=500)


def build_router(*, db, get_current_user) -> APIRouter:
    router = APIRouter(tags=["show-approvals"])

    def _on() -> None:
        if not approvals.enabled():
            raise HTTPException(404, "Not found")

    async def _horse(horse_id: str, user: Dict[str, Any]) -> Dict[str, Any]:
        horse = await db.horses.find_one(horse_read_filter(user, {"id": horse_id}), {"_id": 0})
        if not horse:
            raise HTTPException(404, "Horse not found")
        return horse

    async def _row(horse: Dict[str, Any], approval_id: str) -> Dict[str, Any]:
        row = await db[approvals.COLLECTION].find_one({"id": approval_id, "horse_id": horse["id"],
                                                       "barn_id": horse.get("barn_id")}, {"_id": 0})
        if not row:
            raise HTTPException(404, "Show request not found")
        return row

    @router.get("/horses/{horse_id}/show-approvals")
    async def list_show_approvals(horse_id: str, user=Depends(get_current_user)):
        _on()
        horse = await _horse(horse_id, user)
        # Owner-side readers (a minor owner, a guardian) read; only acts_as_owner decides (core).
        owner = await grants.reads_as_owner(db, user, horse)
        decides = await grants.acts_as_owner(db, user, horse)
        from core.tenancy import resolve_barn_id
        manages = grants.has_oversight(user) and resolve_barn_id(user) == horse.get("barn_id")
        # The same lessee test as asking: a grantee of a lease in effect on the horse.
        lessee = bool(await approvals.lessee_leases(db, horse, user.get("id")))
        items = await approvals.list_for(db, actor=user, horse=horse, owner=owner)
        # Only the owner, barn management, the lessee, or someone with requests of their own reads them.
        if not (owner or manages or lessee or items):
            raise HTTPException(403, "Show approvals are for the horse's owner, its lessee, and barn management.")
        can_request = False
        if lessee:
            answer = await lease_terms.permits(db, horse_id=horse["id"], person_user_id=user["id"], use="compete")
            can_request = bool(answer.get("restricted")) and answer.get("reason") in approvals.NEEDS_APPROVAL
        return {"horse_id": horse_id, "items": items, "count": len(items), "viewer_is_owner": decides,
                "can_request": can_request, "disclosure_wording": lease_terms.DISCLOSURE_WORDING}

    @router.post("/horses/{horse_id}/show-approvals")
    async def request_show(horse_id: str, body: ShowRequestIn, user=Depends(get_current_user)):
        _on()
        horse = await _horse(horse_id, user)
        return {"ok": True, **await approvals.request(db, actor=user, horse=horse, body=body.model_dump())}

    @router.post("/horses/{horse_id}/show-approvals/{approval_id}/decide")
    async def decide_show(horse_id: str, approval_id: str, body: DecideIn, user=Depends(get_current_user)):
        _on()
        horse = await _horse(horse_id, user)
        return {"ok": True, "approval": await approvals.decide(
            db, actor=user, horse=horse, row=await _row(horse, approval_id), approve=body.approve,
            agree_disclosure=body.agree_disclosure, contact_kind=body.contact_kind, reason=body.reason)}

    @router.post("/horses/{horse_id}/show-approvals/{approval_id}/revoke")
    async def revoke_show(horse_id: str, approval_id: str, body: ReasonIn, user=Depends(get_current_user)):
        _on()
        horse = await _horse(horse_id, user)
        return {"ok": True, "approval": await approvals.revoke(db, actor=user, horse=horse,
                                                               row=await _row(horse, approval_id), reason=body.reason)}

    @router.post("/horses/{horse_id}/show-approvals/{approval_id}/withdraw")
    async def withdraw_show(horse_id: str, approval_id: str, user=Depends(get_current_user)):
        _on()
        horse = await _horse(horse_id, user)
        return {"ok": True, "approval": await approvals.withdraw(db, actor=user, horse=horse,
                                                                 row=await _row(horse, approval_id))}

    return router
